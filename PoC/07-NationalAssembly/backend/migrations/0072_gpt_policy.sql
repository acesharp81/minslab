-- This is an additive policy history. Existing usage and grants remain authoritative.
CREATE TABLE gpt_policy_versions (
    version bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    roles jsonb NOT NULL,
    reason text NOT NULL
);
INSERT INTO gpt_policy_versions(roles, reason) VALUES ('{
 "daily_mini":{"model":"gpt-5.4-mini","label":"GPT-5.4 mini","input":0.75,"output":4.5,"cached":0.075},
 "daily_main":{"model":"gpt-5.4","label":"GPT-5.4","input":2.5,"output":15,"cached":0.25},
 "light_luna":{"model":"gpt-6-luna","label":"GPT-6 Luna","input":0.1,"output":0.5,"cached":0.01},
 "light_terra":{"model":"gpt-6.1-terra","label":"GPT-6.1 Terra","input":1,"output":5,"cached":0.05},
 "standard_astra":{"model":"gpt-6.3-astra","label":"GPT-6.3 Astra","input":8,"output":40,"cached":0.4}
}', 'Initial standard short-context profiles');

CREATE TABLE gpt_policy_calls (
    event_id text PRIMARY KEY REFERENCES shared_model_reservations(event_id),
    version bigint NOT NULL REFERENCES gpt_policy_versions(version),
    role text NOT NULL,
    workload text NOT NULL,
    input_bound integer NOT NULL,
    output_bound integer NOT NULL,
    outcome text NOT NULL DEFAULT 'reserved'
);
CREATE INDEX gpt_policy_calls_version_idx ON gpt_policy_calls(version,role);
