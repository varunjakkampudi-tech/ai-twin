-- Migration 002: checkout orders, refunds, webhook replay columns, RLS.
CREATE TABLE IF NOT EXISTS checkout_orders(provider_ref TEXT PRIMARY KEY, workspace_id TEXT, plan TEXT, provider TEXT, amount_paise INTEGER, status TEXT DEFAULT 'pending', created_at DOUBLE PRECISION, expires_at DOUBLE PRECISION, paid_at DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS refund_requests(id TEXT PRIMARY KEY, workspace_id TEXT, order_id TEXT, amount_paise INTEGER, reason TEXT DEFAULT '', status TEXT DEFAULT 'requested', idempotency_key TEXT UNIQUE, created_at DOUBLE PRECISION, updated_at DOUBLE PRECISION);
ALTER TABLE billing_events ADD COLUMN IF NOT EXISTS payload_hash TEXT DEFAULT '';
ALTER TABLE billing_events ADD COLUMN IF NOT EXISTS provider_ref TEXT DEFAULT '';
ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY;
ALTER TABLE memberships ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_config ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE subscriptions ENABLE ROW LEVEL SECURITY;
ALTER TABLE billing_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE checkout_orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE refund_requests ENABLE ROW LEVEL SECURITY;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE policyname='tenant_isolation' AND tablename='workspaces') THEN
    CREATE POLICY tenant_isolation ON workspaces USING (id=current_setting('app.workspace_id',true));
    CREATE POLICY tenant_isolation ON memberships USING (workspace_id=current_setting('app.workspace_id',true));
    CREATE POLICY tenant_isolation ON tenant_config USING (workspace_id=current_setting('app.workspace_id',true));
    CREATE POLICY tenant_isolation ON usage_events USING (workspace_id=current_setting('app.workspace_id',true));
    CREATE POLICY tenant_isolation ON subscriptions USING (workspace_id=current_setting('app.workspace_id',true));
    CREATE POLICY tenant_isolation ON billing_events USING (workspace_id=current_setting('app.workspace_id',true));
    CREATE POLICY tenant_isolation ON checkout_orders USING (workspace_id=current_setting('app.workspace_id',true));
    CREATE POLICY tenant_isolation ON refund_requests USING (workspace_id=current_setting('app.workspace_id',true));
  END IF;
END $$;
INSERT INTO schema_migrations VALUES(2, extract(epoch from now())) ON CONFLICT DO NOTHING;
