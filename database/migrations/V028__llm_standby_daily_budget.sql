-- Reserve one paid outbound standby request before contacting the provider.
CREATE TABLE llm_standby_daily_budget (
    budget_date   DATE NOT NULL,
    purpose       TEXT NOT NULL CHECK (purpose IN ('answer', 'daily_report')),
    used_requests INTEGER NOT NULL CHECK (used_requests > 0),
    PRIMARY KEY (budget_date, purpose)
);

CREATE FUNCTION try_reserve_llm_standby_request(request_purpose TEXT, request_limit INTEGER)
RETURNS BOOLEAN
LANGUAGE sql
VOLATILE
AS $$
    WITH admitted AS (
        INSERT INTO llm_standby_daily_budget (budget_date, purpose, used_requests)
        SELECT (statement_timestamp() AT TIME ZONE 'Asia/Shanghai')::date, request_purpose, 1
        WHERE request_limit > 0
        ON CONFLICT (budget_date, purpose)
        DO UPDATE SET used_requests = llm_standby_daily_budget.used_requests + 1
        WHERE llm_standby_daily_budget.used_requests < request_limit
        RETURNING 1
    )
    SELECT EXISTS (SELECT 1 FROM admitted);
$$;
