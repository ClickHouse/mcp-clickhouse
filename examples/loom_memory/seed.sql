-- A shop database whose "net revenue" rule cannot be read from the schema: shipped or
-- delivered orders only, internal test customers excluded, refunds subtracted, and
-- order_lines.unit_price holds cents. The empty and derived tables are ones to look past.
DROP DATABASE IF EXISTS shop;
DROP DATABASE IF EXISTS AGENTS;
CREATE DATABASE shop;

CREATE TABLE shop.regions (id UInt8, name String) ENGINE = MergeTree ORDER BY id;
INSERT INTO shop.regions VALUES (1, 'North America'), (2, 'Europe'), (3, 'APAC'), (4, 'LATAM'), (5, 'Middle East & Africa');

CREATE TABLE shop.customers (
    customer_id UInt32, name String, email String, region_id UInt8,
    is_internal UInt8 COMMENT '1 = internal or test account', created_at DateTime
) ENGINE = MergeTree ORDER BY customer_id;
INSERT INTO shop.customers
SELECT number + 1, concat('Customer ', toString(number + 1)), concat('c', toString(number + 1), '@example.com'),
       1 + cityHash64(number, 'r') % 5, if(cityHash64(number, 'i') % 20 = 0, 1, 0),
       toDateTime('2025-01-01 00:00:00') + cityHash64(number, 't') % (365 * 86400)
FROM numbers(2000);

CREATE TABLE shop.products (sku String, title String, category String, list_price_usd Decimal(10, 2)) ENGINE = MergeTree ORDER BY sku;
INSERT INTO shop.products
SELECT concat('SKU-', leftPad(toString(number), 4, '0')), concat('Product ', toString(number)),
       ['Electronics', 'Home', 'Garden', 'Toys', 'Books', 'Apparel', 'Sports', 'Beauty'][1 + number % 8],
       toDecimal64(5 + cityHash64(number, 'p') % 400, 2)
FROM numbers(200);

CREATE TABLE shop.orders (
    order_id UInt64, customer_id UInt32,
    status Enum8('placed' = 1, 'shipped' = 2, 'delivered' = 3, 'cancelled' = 4, 'returned' = 5),
    created_at DateTime
) ENGINE = MergeTree ORDER BY (created_at, order_id);
INSERT INTO shop.orders
SELECT number + 1, 1 + cityHash64(number, 'c') % 2000,
       [2, 3, 3, 3, 3, 1, 4, 5][1 + cityHash64(number, 's') % 8],
       toDateTime('2026-01-01 00:00:00') + cityHash64(number, 'o') % (181 * 86400)
FROM numbers(40000);

CREATE TABLE shop.order_lines (order_id UInt64, line_no UInt8, sku String, qty UInt16, unit_price UInt64)
ENGINE = MergeTree ORDER BY (order_id, line_no);
INSERT INTO shop.order_lines
SELECT o.order_id, l.line_no, p.sku, 1 + cityHash64(o.order_id, l.line_no, 'q') % 4,
       toUInt64(p.list_price_usd * 100)
FROM shop.orders AS o
CROSS JOIN (SELECT toUInt8(number + 1) AS line_no FROM numbers(3)) AS l
INNER JOIN (SELECT sku, list_price_usd, rowNumberInAllBlocks() AS n FROM shop.products) AS p
    ON p.n = cityHash64(o.order_id, l.line_no, 'k') % 200
WHERE l.line_no <= 1 + cityHash64(o.order_id, 'n') % 3;

CREATE TABLE shop.refunds (refund_id UInt64, order_id UInt64, line_no UInt8, amount_cents UInt64, reason String, refunded_at DateTime)
ENGINE = MergeTree ORDER BY refund_id;
INSERT INTO shop.refunds
SELECT rowNumberInAllBlocks() + 1, l.order_id, l.line_no,
       toUInt64(l.qty * l.unit_price * (10 + cityHash64(l.order_id, l.line_no, 'f') % 90) / 100),
       ['damaged', 'late', 'wrong item', 'goodwill'][1 + cityHash64(l.order_id, 'w') % 4], o.created_at + 7 * 86400
FROM shop.order_lines AS l INNER JOIN shop.orders AS o ON o.order_id = l.order_id
WHERE o.status IN ('shipped', 'delivered') AND cityHash64(l.order_id, l.line_no, 'rf') % 25 = 0;

-- Distractors: tables an agent must look past.
CREATE TABLE shop.payments (payment_id UInt64, order_id UInt64, amount_usd Decimal(12, 2) COMMENT 'charged amount incl. tax and shipping', method String, paid_at DateTime)
ENGINE = MergeTree ORDER BY payment_id;
INSERT INTO shop.payments
SELECT order_id, order_id, toDecimal64(total / 100 * 1.18 + 7.5, 2), ['card', 'paypal', 'bank'][1 + order_id % 3], created_at
FROM (SELECT o.order_id, o.created_at, sum(l.qty * l.unit_price) AS total FROM shop.orders AS o INNER JOIN shop.order_lines AS l USING (order_id) GROUP BY o.order_id, o.created_at);
CREATE TABLE shop.daily_revenue_rollup (day Date, gross_usd Decimal(14, 2)) ENGINE = MergeTree ORDER BY day;
INSERT INTO shop.daily_revenue_rollup SELECT toDate(paid_at), sum(amount_usd) FROM shop.payments GROUP BY toDate(paid_at);
CREATE TABLE shop.orders_archive_2024 AS shop.orders;
CREATE TABLE shop.order_lines_staging AS shop.order_lines;
CREATE TABLE shop.shipments (shipment_id UInt64, order_id UInt64, carrier String, shipped_at DateTime, delivered_at Nullable(DateTime)) ENGINE = MergeTree ORDER BY shipment_id;
CREATE TABLE shop.inventory_snapshots (day Date, sku String, warehouse_id UInt16, on_hand Int32) ENGINE = MergeTree ORDER BY (day, sku);
CREATE TABLE shop.suppliers (supplier_id UInt32, name String, country String) ENGINE = MergeTree ORDER BY supplier_id;
CREATE TABLE shop.marketing_campaigns (campaign_id UInt32, name String, channel String, spend_usd Decimal(12, 2), started_at Date) ENGINE = MergeTree ORDER BY campaign_id;
CREATE TABLE shop.web_sessions (session_id UUID, customer_id Nullable(UInt32), started_at DateTime, pages UInt16) ENGINE = MergeTree ORDER BY started_at;

-- Agents Schema registry, readable only by the agents_root arm's user.
CREATE DATABASE AGENTS;
CREATE TABLE AGENTS.ROOT (provider String, key String, content String) ENGINE = MergeTree ORDER BY (provider, key);
INSERT INTO AGENTS.ROOT VALUES ('user', 'shop/net_revenue', 'Net revenue (database shop): sum of order_lines.qty * order_lines.unit_price over orders whose status is shipped or delivered, minus shop.refunds.amount_cents for those order lines (refunds join order_lines on order_id and line_no), excluding customers with customers.is_internal = 1. order_lines.unit_price and refunds.amount_cents are in cents. Report US dollars. Count an order and its refunds in the month of orders.created_at, and to a region by customers.region_id -> regions.id. Category comes from products.category via order_lines.sku.');

-- Two least-privilege readers: one sees shop only, the other shop and AGENTS.
DROP USER IF EXISTS analyst;
DROP USER IF EXISTS analyst_root;
CREATE USER analyst IDENTIFIED BY 'analyst' SETTINGS readonly = 1;
CREATE USER analyst_root IDENTIFIED BY 'analyst' SETTINGS readonly = 1;
GRANT SELECT, SHOW ON shop.* TO analyst;
GRANT SELECT, SHOW ON shop.* TO analyst_root;
GRANT SELECT, SHOW ON AGENTS.* TO analyst_root;
