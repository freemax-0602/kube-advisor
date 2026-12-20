-- Выполняет оператор в целевой БД после ревью; схема app создаётся инфраструктурой.
CREATE TABLE app.diagnostic_jobs (
    request_id uuid PRIMARY KEY,
    request jsonb NOT NULL,
    snapshot jsonb NOT NULL,
    state text NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'queued', 'running', 'completed', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
    report jsonb,
    CHECK ((state = 'completed') = (report IS NOT NULL))
);
