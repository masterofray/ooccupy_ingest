/* Add database-side guardrails for structured compensation and remote classification. */
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname='jobs_salary_period_check' AND conrelid='jobs'::regclass
  ) THEN
    ALTER TABLE jobs ADD CONSTRAINT jobs_salary_period_check
      CHECK (salary_period IS NULL OR salary_period IN ('hourly','daily','weekly','monthly','annual'));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname='jobs_remote_type_check' AND conrelid='jobs'::regclass
  ) THEN
    ALTER TABLE jobs ADD CONSTRAINT jobs_remote_type_check
      CHECK (remote_type IN ('fully_remote','hybrid','onsite','unknown'));
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conname='jobs_annualized_salary_range_check' AND conrelid='jobs'::regclass
  ) THEN
    ALTER TABLE jobs ADD CONSTRAINT jobs_annualized_salary_range_check
      CHECK (
        (salary_min_annualized IS NULL OR salary_min_annualized >= 0)
        AND (salary_max_annualized IS NULL OR salary_max_annualized >= 0)
        AND (salary_min_annualized IS NULL OR salary_max_annualized IS NULL
             OR salary_max_annualized >= salary_min_annualized)
      );
  END IF;
END $$;
