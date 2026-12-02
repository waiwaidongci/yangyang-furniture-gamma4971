CREATE TABLE upholstery_ledgers (
    run_id uuid PRIMARY KEY REFERENCES runs(id),
    state jsonb NOT NULL CHECK (jsonb_typeof(state) = 'object'),
    updated_by uuid REFERENCES users(id),
    updated_at timestamptz NOT NULL DEFAULT now()
);
