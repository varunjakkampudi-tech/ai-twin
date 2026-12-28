-- Migration 002: checkout orders, refunds, webhook replay columns, RLS.
-- Assumes migration 001 (users/workspaces/.../billing_events) applied.
--
-- RLS notes (all three are required for tenant isolation to be real):
--   * FORCE ROW LEVEL SECURITY: without it the table owner bypasses
--     every policy, and the app role normally owns these tables.
--     (A superuser or BYPASSRLS role still bypasses RLS even with
--     FORCE -- the application must connect as a non-superuser role
--     and set app.workspace_id per transaction, or every tenant
--     query fails closed returning/writing nothing.)
--   * Explicit WITH CHECK: writes must not create or move a row into
--     another workspace, independent of the USING clause.
--   * nullif(..., ''): an unset app.workspace_id reads back as ''
--     with missing_ok=true; comparing against '' would match rows
--     whose workspace_id is '' instead of failing closed.
-- Policies are dropped/recreated per table so re-running this file
-- (or repairing a partially applied run) converges instead of
-- silently skipping missing policies or erroring on duplicates.
CREATE TABLE IF NOT EXISTS checkout_orders(provider_ref TEXT PRIMARY KEY, workspace_id TEXT, plan TEXT, provider TEXT, amount_paise INTEGER, status TEXT DEFAULT 'pending', created_at DOUBLE PRECISION, expires_at DOUBLE PRECISION, paid_at DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS refund_requests(id TEXT PRIMARY KEY, workspace_id TEXT, order_id TEXT, amount_paise INTEGER, reason TEXT DEFAULT '', status TEXT DEFAULT 'requested', idempotency_key TEXT UNIQUE, created_at DOUBLE PRECISION, updated_at DOUBLE PRECISION);
ALTER TABLE billing_events ADD COLUMN IF NOT EXISTS payload_hash TEXT DEFAULT '';
ALTER TABLE billing_events ADD COLUMN IF NOT EXISTS provider_ref TEXT DEFAULT '';
ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY;
ALTER TABLE workspaces FORCE ROW LEVEL SECURITY;
ALTER TABLE memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE memberships FORCE ROW LEVEL SECURITY;
ALTER TABLE tenant_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_config FORCE ROW LEVEL SECURITY;
ALTER TABLE usage_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage_events FORCE ROW LEVEL SECURITY;
ALTER TABLE subscriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE subscriptions FORCE ROW LEVEL SECURITY;
ALTER TABLE billing_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE billing_events FORCE ROW LEVEL SECURITY;
ALTER TABLE checkout_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE checkout_orders FORCE ROW LEVEL SECURITY;
ALTER TABLE refund_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE refund_requests FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON workspaces;
CREATE POLICY tenant_isolation ON workspaces
  USING (id = nullif(current_setting('app.workspace_id', true), ''))
  WITH CHECK (id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON memberships;
CREATE POLICY tenant_isolation ON memberships
  USING (workspace_id = nullif(current_setting('app.workspace_id', true), ''))
  WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON tenant_config;
CREATE POLICY tenant_isolation ON tenant_config
  USING (workspace_id = nullif(current_setting('app.workspace_id', true), ''))
  WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON usage_events;
CREATE POLICY tenant_isolation ON usage_events
  USING (workspace_id = nullif(current_setting('app.workspace_id', true), ''))
  WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON subscriptions;
CREATE POLICY tenant_isolation ON subscriptions
  USING (workspace_id = nullif(current_setting('app.workspace_id', true), ''))
  WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON billing_events;
CREATE POLICY tenant_isolation ON billing_events
  USING (workspace_id = nullif(current_setting('app.workspace_id', true), ''))
  WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON checkout_orders;
CREATE POLICY tenant_isolation ON checkout_orders
  USING (workspace_id = nullif(current_setting('app.workspace_id', true), ''))
  WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
DROP POLICY IF EXISTS tenant_isolation ON refund_requests;
CREATE POLICY tenant_isolation ON refund_requests
  USING (workspace_id = nullif(current_setting('app.workspace_id', true), ''))
  WITH CHECK (workspace_id = nullif(current_setting('app.workspace_id', true), ''));
CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at DOUBLE PRECISION);
INSERT INTO schema_migrations VALUES(2, extract(epoch from now())) ON CONFLICT DO NOTHING;
