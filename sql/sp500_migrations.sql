-- Additive PostgreSQL migrations for S&P 500 financial monitoring extension.
-- Reuses company_quarterly_facts, company_filing_versions, sector_audit_queue, and exceptions.

CREATE TABLE IF NOT EXISTS public.company_registry (
  cik text PRIMARY KEY,
  ticker text NOT NULL,
  alt_tickers text[] NOT NULL DEFAULT '{}',
  company text NOT NULL,
  gics_sector text NOT NULL DEFAULT '',
  gics_sub_industry text NOT NULL DEFAULT '',
  sic text NOT NULL DEFAULT '',
  sector_profile text NOT NULL DEFAULT 'industrial'
    CHECK (sector_profile IN ('industrial', 'bank', 'insurer', 'reit', 'utility')),
  membership_status text NOT NULL DEFAULT 'active'
    CHECK (membership_status IN ('active', 'removed')),
  first_seen_date date NOT NULL DEFAULT CURRENT_DATE,
  last_seen_date date NOT NULL DEFAULT CURRENT_DATE,
  removed_date date,
  snapshot_date date NOT NULL DEFAULT CURRENT_DATE,
  source_provenance text NOT NULL DEFAULT '',
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_company_registry_status
  ON public.company_registry (membership_status, gics_sector);

CREATE TABLE IF NOT EXISTS public.company_registry_history (
  id bigserial PRIMARY KEY,
  cik text NOT NULL,
  ticker text NOT NULL,
  company text NOT NULL,
  gics_sector text NOT NULL DEFAULT '',
  gics_sub_industry text NOT NULL DEFAULT '',
  membership_status text NOT NULL CHECK (membership_status IN ('active', 'removed')),
  snapshot_date date NOT NULL,
  source_provenance text NOT NULL DEFAULT '',
  recorded_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (cik, snapshot_date, membership_status)
);

CREATE TABLE IF NOT EXISTS public.sp500_discovery_checkpoints (
  run_id text PRIMARY KEY,
  last_completed_cik text NOT NULL DEFAULT '',
  window_start date NOT NULL,
  window_end date NOT NULL,
  scanned_count integer NOT NULL DEFAULT 0,
  discovered_count integer NOT NULL DEFAULT 0,
  status text NOT NULL DEFAULT 'in_progress'
    CHECK (status IN ('in_progress', 'completed', 'failed')),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS public.sp500_ingestion_jobs (
  id bigserial PRIMARY KEY,
  cik text NOT NULL,
  accession text NOT NULL,
  form text NOT NULL,
  filing_date date NOT NULL,
  period_end date NOT NULL,
  status text NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued', 'claimed', 'succeeded', 'failed', 'dead_letter')),
  worker_id text,
  claim_token text,
  heartbeat_at timestamptz,
  lease_expires_at timestamptz,
  attempt_count integer NOT NULL DEFAULT 0,
  max_attempts integer NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 3),
  next_attempt_at timestamptz,
  failure_reason text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_sp500_jobs_one_active
  ON public.sp500_ingestion_jobs (cik, accession)
  WHERE status IN ('queued', 'claimed', 'succeeded');

CREATE INDEX IF NOT EXISTS idx_sp500_jobs_claimable
  ON public.sp500_ingestion_jobs (status, next_attempt_at, lease_expires_at, id);
