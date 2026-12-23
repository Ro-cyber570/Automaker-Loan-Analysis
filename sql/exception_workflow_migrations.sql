-- Additive PostgreSQL migrations for FilingSignal persistent exception workflow & resolution overlay.
-- Preserves existing production financial tables (company_quarterly_facts) and existing views.

CREATE TABLE IF NOT EXISTS public.exceptions (
  id bigserial PRIMARY KEY,
  cik text NOT NULL,
  accession text NOT NULL,
  fiscal_year integer,
  fiscal_quarter integer CHECK (fiscal_quarter BETWEEN 1 AND 4),
  period_end date NOT NULL,
  metric text NOT NULL,
  scope text NOT NULL DEFAULT 'consolidated',
  filing_version_id bigint,
  source_run_id bigint,
  source_mode text NOT NULL DEFAULT 'sector_fsds',
  investigation_status text NOT NULL DEFAULT 'open'
    CHECK (investigation_status IN ('open', 'in_progress', 'waiting_for_ai_capacity', 'partial_resolution', 'awaiting_approval', 'approved', 'rejected', 'abstained', 'superseded', 'suspended')),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (cik, accession, period_end, metric, scope)
);

CREATE INDEX IF NOT EXISTS idx_exceptions_status
  ON public.exceptions (investigation_status, period_end DESC);

CREATE TABLE IF NOT EXISTS public.evidence (
  id bigserial PRIMARY KEY,
  exception_id bigint NOT NULL REFERENCES public.exceptions(id) ON DELETE CASCADE,
  evidence_id text NOT NULL,
  cik text NOT NULL,
  accession text NOT NULL,
  period_end date NOT NULL,
  concept text NOT NULL,
  taxonomy_version text NOT NULL DEFAULT '',
  dimensions text NOT NULL DEFAULT '',
  quarters integer NOT NULL DEFAULT 0,
  value numeric,
  conflict boolean NOT NULL DEFAULT false,
  candidate_values jsonb NOT NULL DEFAULT '[]'::jsonb,
  unit text NOT NULL DEFAULT 'USD',
  scale integer NOT NULL DEFAULT 1,
  statement_label text NOT NULL DEFAULT '',
  source_ref text NOT NULL DEFAULT '',
  retrieved_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (exception_id, evidence_id)
);

CREATE TABLE IF NOT EXISTS public.disclosure_facts (
  evidence_id bigint PRIMARY KEY REFERENCES public.evidence(id) ON DELETE CASCADE,
  extraction_method text NOT NULL CHECK (extraction_method IN ('xbrl_tagged', 'html_table')),
  table_headers jsonb NOT NULL DEFAULT '[]'::jsonb,
  row_label text NOT NULL DEFAULT '',
  period_label text NOT NULL DEFAULT '',
  measurement_basis text NOT NULL DEFAULT '',
  is_explicit_zero boolean NOT NULL DEFAULT false,
  is_missing boolean NOT NULL DEFAULT false,
  ambiguous_header boolean NOT NULL DEFAULT false,
  conflict_sources jsonb NOT NULL DEFAULT '[]'::jsonb
);

CREATE TABLE IF NOT EXISTS public.resolutions (
  id bigserial PRIMARY KEY,
  exception_id bigint NOT NULL REFERENCES public.exceptions(id) ON DELETE CASCADE,
  idempotency_key text NOT NULL UNIQUE,
  resolution_path text NOT NULL,
  proposal_status text NOT NULL,
  proposed_value_usd_m numeric,
  verified_value_usd_m numeric,
  units text NOT NULL DEFAULT 'USD_M',
  verification_decision text NOT NULL,
  reconciliation_basis text NOT NULL DEFAULT '',
  explanation text NOT NULL DEFAULT '',
  cited_evidence_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
  rule_id text NOT NULL DEFAULT '',
  rule_version text NOT NULL DEFAULT '',
  calculation_trace jsonb NOT NULL DEFAULT '{}'::jsonb,
  partial_resolution jsonb,
  approval_status text NOT NULL DEFAULT 'pending_human_approval'
    CHECK (approval_status IN ('pending_human_approval', 'approved', 'rejected', 'abstained', 'superseded', 'suspended', 'partial_unverified')),
  reviewed_by text,
  reviewed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.resolutions
  ADD COLUMN IF NOT EXISTS rule_id text NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS rule_version text NOT NULL DEFAULT '',
  ADD COLUMN IF NOT EXISTS calculation_trace jsonb NOT NULL DEFAULT '{}'::jsonb,
  ADD COLUMN IF NOT EXISTS partial_resolution jsonb;

CREATE INDEX IF NOT EXISTS idx_resolutions_exception
  ON public.resolutions (exception_id, created_at DESC);

CREATE UNIQUE INDEX IF NOT EXISTS idx_resolutions_one_approved_per_exception
  ON public.resolutions (exception_id)
  WHERE approval_status = 'approved';

CREATE TABLE IF NOT EXISTS public.audit_history (
  id bigserial PRIMARY KEY,
  exception_id bigint NOT NULL REFERENCES public.exceptions(id) ON DELETE CASCADE,
  resolution_id bigint REFERENCES public.resolutions(id) ON DELETE SET NULL,
  event_type text NOT NULL,
  actor text NOT NULL DEFAULT 'system',
  payload jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_audit_history_exception
  ON public.audit_history (exception_id, created_at ASC);

CREATE OR REPLACE FUNCTION public.prevent_audit_history_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
  RAISE EXCEPTION 'audit_history is immutable: % is not permitted', TG_OP;
END;
$$;

DROP TRIGGER IF EXISTS trg_audit_history_immutable ON public.audit_history;
CREATE TRIGGER trg_audit_history_immutable
  BEFORE UPDATE OR DELETE ON public.audit_history
  FOR EACH ROW
  EXECUTE FUNCTION public.prevent_audit_history_mutation();

-- Shared unambiguous active filing revision lookup used by both approval and auto-publication.
CREATE OR REPLACE FUNCTION public.get_active_filing_revision(
  p_cik text,
  p_period_end date
)
RETURNS TABLE(
  accession text,
  source_run_id bigint
)
LANGUAGE sql
STABLE
AS $$
  SELECT q.accession, q.source_run_id
    FROM public.company_quarterly_facts q
   WHERE q.cik = p_cik
     AND q.period_end = p_period_end
   ORDER BY q.fiscal_year DESC, q.fiscal_quarter DESC
   LIMIT 1;
$$;

-- Shared PostgreSQL transactional approval/rejection function used by both Python and Next.js.
CREATE OR REPLACE FUNCTION public.approve_exception_resolution(
  p_exception_id bigint,
  p_resolution_id bigint,
  p_approved boolean,
  p_reviewer text,
  p_note text DEFAULT ''
)
RETURNS TABLE(
  exception_id bigint,
  resolution_id bigint,
  approval_status text,
  audit_id bigint
)
LANGUAGE plpgsql
AS $$
DECLARE
  v_cik text;
  v_accession text;
  v_period_end date;
  v_exc_run_id bigint;
  v_inv_status text;
  v_res_status text;
  v_active_acc text;
  v_active_run_id bigint;
  v_new_status text;
  v_event_type text;
  v_audit_id bigint;
BEGIN
  IF p_reviewer IS NULL OR btrim(p_reviewer) = '' THEN
    RAISE EXCEPTION 'Reviewer is required';
  END IF;

  SELECT e.cik, e.accession, e.period_end, e.source_run_id, e.investigation_status
    INTO v_cik, v_accession, v_period_end, v_exc_run_id, v_inv_status
    FROM public.exceptions e
   WHERE e.id = p_exception_id
     FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Exception % not found', p_exception_id;
  END IF;

  SELECT r.approval_status
    INTO v_res_status
    FROM public.resolutions r
   WHERE r.id = p_resolution_id AND r.exception_id = p_exception_id
     FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Resolution % not found for exception %', p_resolution_id, p_exception_id;
  END IF;

  IF v_res_status <> 'pending_human_approval' THEN
    RAISE EXCEPTION 'Resolution % is not pending approval (status=%)', p_resolution_id, v_res_status;
  END IF;

  IF p_approved THEN
    IF v_inv_status = 'approved' THEN
      RAISE EXCEPTION 'Concurrent approval rejected: exception % already approved', p_exception_id;
    END IF;
    IF v_exc_run_id IS NULL THEN
      RAISE EXCEPTION 'Stale or unversioned proposal: exception % lacks source_run_id', p_exception_id;
    END IF;

    SELECT a.accession, a.source_run_id
      INTO v_active_acc, v_active_run_id
      FROM public.get_active_filing_revision(v_cik, v_period_end) a;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'Stale proposal: no active company_quarterly_facts row for (%, %)', v_cik, v_period_end;
    END IF;
    IF v_active_acc <> v_accession OR v_active_run_id IS NULL OR v_active_run_id <> v_exc_run_id THEN
      RAISE EXCEPTION 'Stale proposal: active record (%, run=%) supersedes (%, run=%)',
        v_active_acc, v_active_run_id, v_accession, v_exc_run_id;
    END IF;
    v_new_status := 'approved';
    v_event_type := 'human_approved';
  ELSE
    v_new_status := 'rejected';
    v_event_type := 'human_rejected';
  END IF;

  UPDATE public.resolutions
     SET approval_status = v_new_status,
         reviewed_by = p_reviewer,
         reviewed_at = now()
   WHERE id = p_resolution_id AND public.resolutions.exception_id = p_exception_id;

  UPDATE public.exceptions
     SET investigation_status = v_new_status,
         updated_at = now()
   WHERE id = p_exception_id;

  INSERT INTO public.audit_history (exception_id, resolution_id, event_type, actor, payload)
  VALUES (
    p_exception_id,
    p_resolution_id,
    v_event_type,
    p_reviewer,
    jsonb_build_object('note', COALESCE(p_note, ''))
  )
  RETURNING id INTO v_audit_id;

  RETURN QUERY SELECT p_exception_id, p_resolution_id, v_new_status, v_audit_id;
END;
$$;

-- Automatic publication for deterministically verified & fresh resolutions (never publishes partial or stale rows).
CREATE OR REPLACE FUNCTION public.auto_publish_verified_resolution(
  p_exception_id bigint,
  p_resolution_id bigint,
  p_actor text DEFAULT 'auto_publisher',
  p_note text DEFAULT 'verified_and_fresh'
)
RETURNS TABLE(
  exception_id bigint,
  resolution_id bigint,
  approval_status text,
  published boolean,
  audit_id bigint
)
LANGUAGE plpgsql
AS $$
DECLARE
  v_cik text;
  v_accession text;
  v_period_end date;
  v_exc_run_id bigint;
  v_inv_status text;
  v_res_status text;
  v_verified_val numeric;
  v_active_acc text;
  v_active_run_id bigint;
  v_audit_id bigint;
BEGIN
  SELECT e.cik, e.accession, e.period_end, e.source_run_id, e.investigation_status
    INTO v_cik, v_accession, v_period_end, v_exc_run_id, v_inv_status
    FROM public.exceptions e
   WHERE e.id = p_exception_id
     FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Exception % not found', p_exception_id;
  END IF;

  SELECT r.approval_status, r.verified_value_usd_m
    INTO v_res_status, v_verified_val
    FROM public.resolutions r
   WHERE r.id = p_resolution_id AND r.exception_id = p_exception_id
     FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Resolution % not found for exception %', p_resolution_id, p_exception_id;
  END IF;

  -- Freshness & eligibility checks: must be pending_human_approval with non-null verified value & source_run_id
  IF v_res_status <> 'pending_human_approval' OR v_verified_val IS NULL OR v_exc_run_id IS NULL OR v_inv_status = 'approved' THEN
    RETURN QUERY SELECT p_exception_id, p_resolution_id, v_res_status, false, NULL::bigint;
    RETURN;
  END IF;

  SELECT a.accession, a.source_run_id
    INTO v_active_acc, v_active_run_id
    FROM public.get_active_filing_revision(v_cik, v_period_end) a;
  IF NOT FOUND OR v_active_acc <> v_accession OR v_active_run_id IS NULL OR v_active_run_id <> v_exc_run_id THEN
    RETURN QUERY SELECT p_exception_id, p_resolution_id, v_res_status, false, NULL::bigint;
    RETURN;
  END IF;

  UPDATE public.resolutions
     SET approval_status = 'approved',
         reviewed_by = p_actor,
         reviewed_at = now()
   WHERE id = p_resolution_id AND public.resolutions.exception_id = p_exception_id;

  UPDATE public.exceptions
     SET investigation_status = 'approved',
         updated_at = now()
   WHERE id = p_exception_id;

  INSERT INTO public.audit_history (exception_id, resolution_id, event_type, actor, payload)
  VALUES (
    p_exception_id,
    p_resolution_id,
    'auto_published',
    p_actor,
    jsonb_build_object('note', COALESCE(p_note, ''), 'source_run_id', v_exc_run_id)
  )
  RETURNING id INTO v_audit_id;

  RETURN QUERY SELECT p_exception_id, p_resolution_id, 'approved'::text, true, v_audit_id;
END;
$$;

-- Suspend an active approved overlay if independent verification invalidates it (reverts effective view to original).
CREATE OR REPLACE FUNCTION public.suspend_exception_overlay(
  p_exception_id bigint,
  p_actor text,
  p_reason text
)
RETURNS TABLE(
  exception_id bigint,
  resolution_id bigint,
  approval_status text,
  audit_id bigint
)
LANGUAGE plpgsql
AS $$
DECLARE
  v_res_id bigint;
  v_audit_id bigint;
BEGIN
  PERFORM 1 FROM public.exceptions e WHERE e.id = p_exception_id FOR UPDATE;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'Exception % not found', p_exception_id;
  END IF;

  SELECT r.id INTO v_res_id
    FROM public.resolutions r
   WHERE r.exception_id = p_exception_id AND r.approval_status = 'approved'
   ORDER BY r.id DESC
   LIMIT 1
     FOR UPDATE;
  IF NOT FOUND THEN
    RETURN;
  END IF;

  UPDATE public.resolutions
     SET approval_status = 'suspended'
   WHERE id = v_res_id;

  UPDATE public.exceptions
     SET investigation_status = 'suspended',
         updated_at = now()
   WHERE id = p_exception_id;

  INSERT INTO public.audit_history (exception_id, resolution_id, event_type, actor, payload)
  VALUES (
    p_exception_id,
    v_res_id,
    'overlay_suspended',
    p_actor,
    jsonb_build_object('reason', COALESCE(p_reason, ''))
  )
  RETURNING id INTO v_audit_id;

  RETURN QUERY SELECT p_exception_id, v_res_id, 'suspended'::text, v_audit_id;
END;
$$;

-- Persistent disputes & discussion thread (never mutates financial data directly).
CREATE TABLE IF NOT EXISTS public.exception_disputes (
  id bigserial PRIMARY KEY,
  exception_id bigint NOT NULL REFERENCES public.exceptions(id) ON DELETE CASCADE,
  resolution_id bigint REFERENCES public.resolutions(id) ON DELETE SET NULL,
  parent_id bigint REFERENCES public.exception_disputes(id) ON DELETE CASCADE,
  author_email text NOT NULL,
  reason text NOT NULL,
  supporting_evidence_refs jsonb NOT NULL DEFAULT '[]'::jsonb,
  status text NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'reinvestigating', 'resolved', 'comment')),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_exception_disputes_exception
  ON public.exception_disputes (exception_id, created_at ASC);

-- Persistent PostgreSQL investigation job queue
CREATE TABLE IF NOT EXISTS public.investigation_jobs (
  id bigserial PRIMARY KEY,
  exception_id bigint NOT NULL REFERENCES public.exceptions(id) ON DELETE CASCADE,
  status text NOT NULL DEFAULT 'queued'
    CHECK (status IN ('queued', 'claimed', 'succeeded', 'failed', 'dead_letter')),
  worker_id text,
  claim_token text,
  heartbeat_at timestamptz,
  lease_expires_at timestamptz,
  attempt_count integer NOT NULL DEFAULT 0,
  max_attempts integer NOT NULL DEFAULT 3 CHECK (max_attempts BETWEEN 1 AND 3),
  next_attempt_at timestamptz,
  dagster_run_id text,
  failure_reason text NOT NULL DEFAULT '',
  requested_by text NOT NULL DEFAULT 'admin',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE public.investigation_jobs
  ADD COLUMN IF NOT EXISTS next_attempt_at timestamptz;

CREATE TABLE IF NOT EXISTS public.api_rate_limits (
  provider text PRIMARY KEY,
  cooldown_until timestamptz NOT NULL DEFAULT now(),
  reason text NOT NULL DEFAULT '',
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_investigation_jobs_one_active_per_exception
  ON public.investigation_jobs (exception_id)
  WHERE status IN ('queued', 'claimed');

CREATE INDEX IF NOT EXISTS idx_investigation_jobs_claimable
  ON public.investigation_jobs (status, next_attempt_at, lease_expires_at, created_at);

-- Hardened effective reporting view:
-- 1. Requires exact non-null (accession, source_run_id) match.
-- 2. Enforces consecutive quarters and compatible capex_basis for quarterly CapEx derivation.
-- 3. Guards against NULL inputs and zero denominators.
-- 4. Preserves provenance and computes effective_data_status.
CREATE OR REPLACE VIEW public.v_effective_company_quarterly_facts AS
WITH approved_debt AS (
  SELECT DISTINCT ON (e.cik, e.accession, e.period_end)
    e.cik, e.accession, e.period_end, e.filing_version_id, e.source_run_id,
    r.id AS resolution_id, r.verified_value_usd_m, r.reconciliation_basis, r.reviewed_by, r.reviewed_at
  FROM public.exceptions e
  JOIN public.resolutions r ON r.exception_id = e.id
  WHERE e.metric = 'current_debt_usd_m'
    AND e.scope = 'consolidated'
    AND r.approval_status = 'approved'
    AND e.source_run_id IS NOT NULL
  ORDER BY e.cik, e.accession, e.period_end, r.reviewed_at DESC NULLS LAST, r.id DESC
),
approved_capex AS (
  SELECT DISTINCT ON (e.cik, e.accession, e.period_end)
    e.cik, e.accession, e.period_end, e.filing_version_id, e.source_run_id,
    r.id AS resolution_id, r.verified_value_usd_m, r.reconciliation_basis, r.reviewed_by, r.reviewed_at
  FROM public.exceptions e
  JOIN public.resolutions r ON r.exception_id = e.id
  WHERE e.metric = 'capex_ytd_usd_m'
    AND e.scope = 'consolidated'
    AND r.approval_status = 'approved'
    AND e.source_run_id IS NOT NULL
  ORDER BY e.cik, e.accession, e.period_end, r.reviewed_at DESC NULLS LAST, r.id DESC
),
base_effective AS (
  SELECT
    q.*,
    (d.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND d.source_run_id = q.source_run_id) AS debt_overlay_applied,
    (c.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND c.source_run_id = q.source_run_id) AS capex_overlay_applied,
    CASE
      WHEN d.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND d.source_run_id = q.source_run_id
      THEN d.verified_value_usd_m
      ELSE q.current_debt_usd_m
    END AS effective_current_debt_usd_m,
    CASE
      WHEN d.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND d.source_run_id = q.source_run_id
      THEN COALESCE(NULLIF(d.reconciliation_basis, ''), q.debt_basis)
      ELSE q.debt_basis
    END AS effective_debt_basis,
    CASE
      WHEN c.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND c.source_run_id = q.source_run_id
      THEN c.verified_value_usd_m
      ELSE q.capex_ytd_usd_m
    END AS effective_capex_ytd_usd_m,
    CASE
      WHEN c.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND c.source_run_id = q.source_run_id
      THEN COALESCE(NULLIF(c.reconciliation_basis, ''), q.capex_basis)
      ELSE q.capex_basis
    END AS effective_capex_basis,
    COALESCE(
      CASE WHEN d.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND d.source_run_id = q.source_run_id THEN d.resolution_id END,
      CASE WHEN c.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND c.source_run_id = q.source_run_id THEN c.resolution_id END
    ) AS overlay_resolution_id,
    COALESCE(
      CASE WHEN d.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND d.source_run_id = q.source_run_id THEN d.source_run_id END,
      CASE WHEN c.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND c.source_run_id = q.source_run_id THEN c.source_run_id END
    ) AS overlay_source_run_id,
    COALESCE(
      CASE WHEN d.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND d.source_run_id = q.source_run_id THEN d.reviewed_by END,
      CASE WHEN c.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND c.source_run_id = q.source_run_id THEN c.reviewed_by END
    ) AS overlay_reviewed_by,
    COALESCE(
      CASE WHEN d.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND d.source_run_id = q.source_run_id THEN d.reviewed_at END,
      CASE WHEN c.resolution_id IS NOT NULL AND q.source_run_id IS NOT NULL AND c.source_run_id = q.source_run_id THEN c.reviewed_at END
    ) AS overlay_reviewed_at
  FROM public.company_quarterly_facts q
  LEFT JOIN approved_debt d
    ON d.cik = q.cik AND d.accession = q.accession AND d.period_end = q.period_end
  LEFT JOIN approved_capex c
    ON c.cik = q.cik AND c.accession = q.accession AND c.period_end = q.period_end
),
with_prior AS (
  SELECT
    b.*,
    LAG(b.fiscal_quarter) OVER (PARTITION BY b.cik, b.fiscal_year ORDER BY b.fiscal_quarter) AS prev_fiscal_quarter,
    LAG(b.effective_capex_ytd_usd_m) OVER (PARTITION BY b.cik, b.fiscal_year ORDER BY b.fiscal_quarter) AS prev_capex_ytd_usd_m,
    LAG(b.effective_capex_basis) OVER (PARTITION BY b.cik, b.fiscal_year ORDER BY b.fiscal_quarter) AS prev_capex_basis,
    LAG(b.capex_overlay_applied) OVER (PARTITION BY b.cik, b.fiscal_year ORDER BY b.fiscal_quarter) AS prev_capex_overlay_applied
  FROM base_effective b
),
with_quarter_capex AS (
  SELECT
    p.*,
    CASE
      WHEN NOT p.capex_overlay_applied AND NOT COALESCE(p.prev_capex_overlay_applied, false) THEN p.capex_quarter_usd_m
      WHEN p.fiscal_quarter = 1 THEN p.effective_capex_ytd_usd_m
      WHEN p.fiscal_quarter > 1
       AND p.prev_fiscal_quarter = p.fiscal_quarter - 1
       AND p.prev_capex_ytd_usd_m IS NOT NULL
       AND p.effective_capex_ytd_usd_m IS NOT NULL
       AND COALESCE(p.prev_capex_basis, '') <> ''
       AND (
         p.prev_capex_basis = p.effective_capex_basis
         OR (
           p.prev_capex_basis IN ('capex_ppe', 'ppe_machinery_equipment_conditional')
           AND p.effective_capex_basis IN ('capex_ppe', 'ppe_machinery_equipment_conditional')
         )
       )
      THEN p.effective_capex_ytd_usd_m - p.prev_capex_ytd_usd_m
      ELSE NULL
    END AS effective_capex_quarter_usd_m
  FROM with_prior p
)
SELECT
  w.*,
  CASE
    WHEN w.effective_current_debt_usd_m IS NOT NULL
     AND w.effective_current_debt_usd_m > 0
     AND w.cash_usd_m IS NOT NULL
    THEN w.cash_usd_m / w.effective_current_debt_usd_m
    ELSE NULL
  END AS effective_cash_to_current_debt,
  CASE
    WHEN w.ocf_quarter_usd_m IS NOT NULL AND w.effective_capex_quarter_usd_m IS NOT NULL
    THEN w.ocf_quarter_usd_m - w.effective_capex_quarter_usd_m
    ELSE NULL
  END AS effective_free_cash_flow_usd_m,
  CASE
    WHEN (w.debt_overlay_applied OR w.capex_overlay_applied OR COALESCE(w.prev_capex_overlay_applied, false))
     AND w.cash_usd_m IS NOT NULL
     AND w.effective_current_debt_usd_m IS NOT NULL
     AND w.ocf_quarter_usd_m IS NOT NULL
     AND w.effective_capex_quarter_usd_m IS NOT NULL
    THEN 'complete'
    WHEN w.debt_overlay_applied OR w.capex_overlay_applied THEN 'review'
    ELSE w.data_status
  END AS effective_data_status
FROM with_quarter_capex w;
