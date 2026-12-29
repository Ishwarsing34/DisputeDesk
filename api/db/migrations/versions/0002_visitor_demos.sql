-- A visitor demo is marked twice, by its id and by its start time, so no other customer can be deleted by mistake.
ALTER TABLE app.customers ADD COLUMN visitor_since timestamptz
    CHECK (visitor_since IS NULL OR id LIKE 'CUS-V%');

-- The app may not delete cases or refunds. This is the one exception: whole visitor demos that are over.
-- It runs as the owner and also clears the mock PayKart, so that both sides disappear together.
-- The audit log is append only and stays.
CREATE FUNCTION app.delete_old_visitors(older_than_hours integer) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE gone text[]; runs text[];
BEGIN
    SELECT coalesce(array_agg(c.id), '{}') INTO gone FROM app.customers c
    WHERE c.visitor_since < now() - make_interval(hours => greatest(older_than_hours, 1))
      AND NOT EXISTS (SELECT 1 FROM app.sessions s JOIN app.users u ON u.id = s.user_id
                      WHERE u.customer_id = c.id AND s.expires_at > now())
      AND NOT EXISTS (SELECT 1 FROM app.refunds r
                      WHERE r.customer_id = c.id AND r.state IN ('requested', 'unknown'));
    SELECT coalesce(array_agg(id), '{}') INTO runs FROM app.agent_runs WHERE customer_id = ANY (gone);

    DELETE FROM agent_state.checkpoint_writes WHERE thread_id = ANY (runs);
    DELETE FROM agent_state.checkpoint_blobs WHERE thread_id = ANY (runs);
    DELETE FROM agent_state.checkpoints WHERE thread_id = ANY (runs);
    DELETE FROM app.reviews WHERE run_id = ANY (runs);
    DELETE FROM app.agent_runs WHERE customer_id = ANY (gone);
    DELETE FROM app.refunds WHERE customer_id = ANY (gone);
    DELETE FROM app.dispute_files WHERE customer_id = ANY (gone);
    DELETE FROM app.messages WHERE customer_id = ANY (gone);
    DELETE FROM app.disputes WHERE customer_id = ANY (gone);
    DELETE FROM app.duplicate_groups WHERE customer_id = ANY (gone);
    DELETE FROM app.transactions WHERE customer_id = ANY (gone);
    DELETE FROM app.users WHERE customer_id = ANY (gone);
    DELETE FROM app.customers WHERE id = ANY (gone);
    DELETE FROM paykart.refunds r USING paykart.payments p
        WHERE p.id = r.payment_id AND p.customer_id = ANY (gone);
    DELETE FROM paykart.payments WHERE customer_id = ANY (gone);
    RETURN cardinality(gone);
END $$;
REVOKE EXECUTE ON FUNCTION app.delete_old_visitors(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.delete_old_visitors(integer) TO disputedesk_app;
