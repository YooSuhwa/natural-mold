import os
import sys
from urllib.parse import unquote, urlparse
from uuid import UUID

import psycopg


def main() -> None:
    dsn = os.environ["DATABASE_URL_SYNC"]
    source = urlparse(dsn)
    name = unquote(source.path[1:])
    if (
        not os.environ.get("MOLDY_TEST_RUN_ROOT")
        or os.environ.get("E2E_LANE") != "scripted"
        or source.hostname != "127.0.0.1"
        or not (name == "moldy_e2e_scripted" or name.startswith("moldy_e2e_scripted_"))
    ):
        raise ValueError("Usage history requires the isolated scripted database")
    with psycopg.connect(dsn) as db:
        db.execute("SET LOCAL TIME ZONE 'UTC'")
        db.execute(
            """
            CREATE TEMP TABLE report_fixture ON COMMIT DROP AS
            SELECT a.tenant_id, a.org_id, a.user_id, a.id AS agent_id, a.model_id,
                c.id AS conversation_id, gen_random_uuid() AS run_id
            FROM agents a JOIN conversations c ON c.agent_id=a.id AND c.org_id=a.org_id
            JOIN models m ON m.id=a.model_id
            JOIN organization_members om ON om.org_id=a.org_id AND om.user_id=a.user_id
            WHERE a.id=%s AND c.id=%s AND m.provider='e2e_scripted'
            """,
            (UUID(sys.argv[1]), UUID(sys.argv[2])),
        )
        db.execute(HISTORY)
        sample = db.execute(
            "SELECT json_build_object('day', d, 'run_id', run_id)::text "
            "FROM sample_day CROSS JOIN report_fixture"
        ).fetchone()
        if sample is None:
            raise ValueError("No isolated reporting data was prepared")
        print(sample[0])


HISTORY = """
CREATE TEMP TABLE sample_day ON COMMIT DROP AS
SELECT d
FROM report_fixture f
CROSS JOIN (
    SELECT date_trunc('month', current_date)::date - offset_days AS d
    FROM generate_series(3, 26) AS days(offset_days)
) dates
WHERE NOT EXISTS (SELECT 1 FROM daily_spend_user WHERE org_id=f.org_id AND date=d)
  AND NOT EXISTS (SELECT 1 FROM execution_attempts WHERE org_id=f.org_id AND started_at::date=d)
  AND NOT EXISTS (SELECT 1 FROM spend_events WHERE org_id=f.org_id AND spent_on=d)
  AND NOT EXISTS (SELECT 1 FROM approval_grants WHERE org_id=f.org_id AND created_at::date=d)
  AND NOT EXISTS (SELECT 1 FROM conversation_run_tool_receipts WHERE org_id=f.org_id AND created_at::date=d)
ORDER BY d DESC LIMIT 1;

DO $history$
DECLARE
  f report_fixture%ROWTYPE;
  t uuid; o uuid; u uuid; agent uuid; conv uuid; model uuid;
  at_time timestamptz := (SELECT d FROM sample_day) + interval '12 hours';
  rid uuid; req uuid := gen_random_uuid(); part uuid := gen_random_uuid();
  eid uuid; pid uuid := gen_random_uuid(); aid uuid := gen_random_uuid();
  digest text := repeat(replace(req::text,'-',''),2);
  kind text; price numeric; ref_id text;
BEGIN
  SELECT * INTO STRICT f FROM report_fixture;
  t := f.tenant_id; o := f.org_id; u := f.user_id;
  agent := f.agent_id; conv := f.conversation_id; model := f.model_id; rid := f.run_id;
  IF at_time IS NULL THEN RAISE EXCEPTION 'Historical day unavailable'; END IF;
  INSERT INTO conversation_runs(id,tenant_id,org_id,conversation_id,agent_id,user_id,source,status,
    is_active,created_at,updated_at,started_at,completed_at)
    VALUES(rid,t,o,conv,agent,u,'chat','completed',false,at_time,at_time,at_time,at_time);
  INSERT INTO execution_requests(request_id,tenant_id,org_id,scope_kind,scope_id,source_kind,source_id,
    caller_user_id,target_id,revision,accept_key,input_digest,digest_key_version,config_digest,
    accepted_at,deadline,timezone,state)
    VALUES(req,t,o,'org',o,'chat',req::text,u,model,1,digest,digest,'1',digest,at_time,
      at_time+interval '1 hour','UTC','succeeded');
  INSERT INTO execution_participants(participant_id,tenant_id,org_id,scope_kind,scope_id,request_id,
    path_id,run_id,run_source,invoker_type,caller_user_id,actor_agent_id,resource_owner_user_id,
    on_behalf_of_user_id,credential_subject_user_id,billing_scope,policy_version)
    VALUES(part,t,o,'org',o,req,pid,rid,'chat','user',u,agent,u,u,u,'user','1');
  FOR n IN 1..52 LOOP
    eid := gen_random_uuid();
    kind := CASE n WHEN 1 THEN 'chat' WHEN 2 THEN 'workflow_node' WHEN 3 THEN 'private_chat'
                    WHEN 4 THEN 'room_router' ELSE 'memory' END;
    price := CASE n WHEN 1 THEN 1.50 WHEN 3 THEN 0.75 WHEN 4 THEN 2.00 ELSE 0 END;
    ref_id := CASE n WHEN 1 THEN 'req-report' WHEN 2 THEN 'req-flow'
                    WHEN 3 THEN 'reserved-private' WHEN 4 THEN 'reserved-routing'
                    ELSE 'req-memory-'||n END;
    INSERT INTO execution_effects(effect_id,tenant_id,org_id,scope_kind,scope_id,request_id,path_id,
      call_id,slot_key,effect_kind,item_key,args_digest,plan_digest,idempotency_class,state)
      VALUES(eid,t,o,'org',o,req,pid,eid::text,eid::text,'model','single',digest,digest,'read','completed');
    IF n=1 THEN
      INSERT INTO execution_attempts(attempt_id,tenant_id,org_id,scope_kind,scope_id,request_id,
        path_id,effect_id,participant_id,attempt_no,owner_generation,run_id,started_at,ended_at,
        purpose,model_id,transport,outcome,http_status,error_kind,provider_request_id,latency_ms,tokens_cached)
        VALUES(gen_random_uuid(),t,o,'org',o,req,pid,eid,part,1,1,rid,
          at_time-interval '2 seconds',at_time-interval '1.9 seconds',
          'chat',model,'direct','failed',503,'server','req-retry',100,12);
    END IF;
    INSERT INTO execution_attempts(attempt_id,tenant_id,org_id,scope_kind,scope_id,request_id,
      path_id,effect_id,participant_id,attempt_no,owner_generation,run_id,started_at,ended_at,
      purpose,model_id,transport,outcome,http_status,provider_request_id,latency_ms,first_token_ms,tokens_cached,cost_source)
      VALUES(gen_random_uuid(),t,o,'org',o,req,pid,eid,part,CASE WHEN n=1 THEN 2 ELSE 1 END,1,rid,
        at_time-n*interval '1 second',at_time-n*interval '1 second'+interval '300 milliseconds',
        kind,model,'direct','success',200,ref_id,300,80,CASE WHEN n=1 THEN 55 ELSE 0 END,
        CASE WHEN n=2 THEN 'unknown' ELSE 'catalog' END);
    INSERT INTO spend_events(tenant_id,event_id,created_at,settled_at,user_id,org_id,model_id,
      spent_on,tokens_in,tokens_out,cost_usd,request_count,purpose,cost_source)
      VALUES(t,gen_random_uuid(),at_time,at_time,u,o,model,at_time::date,80,20,price,1,kind,
             CASE WHEN n=2 THEN 'unknown' ELSE 'catalog' END);
  END LOOP;
  INSERT INTO daily_spend_user(id,date,user_id,tenant_id,org_id,total_tokens_in,total_tokens_out,
    total_cost_usd,request_count,updated_at) VALUES(gen_random_uuid(),at_time::date,u,t,o,4160,1040,4.25,52,at_time);
  INSERT INTO conversation_run_tool_receipts(run_id,tool_call_id,tenant_id,org_id,resource_key,tool_name,
    effect_kind,status,outcome,arguments_sha256,owner_generation,created_at,updated_at)
    VALUES(rid,'calendar',t,o,'builtin:current_datetime','현재 시각 확인','read','completed','success',
      digest,1,at_time,at_time+interval '250 milliseconds'),
      (rid,'mail',t,o,'mail:send','메일 발송','external_write','auth_rejected','refused',
      digest,1,at_time,at_time+interval '1 second');
  INSERT INTO approval_requests(id,tenant_id,org_id,conversation_id,run_id,interrupt_id,kind,namespace,
    agent_id,agent_name,source,subject_user_id,decider_user_id,decided_by,actions,args_digest,attempt,status,
    channel,decision_no,created_at,expires_at,decided_at)
    VALUES(aid,t,o,conv,rid,aid::text,'tool','[]',agent,'일정 도우미','chat',u,u,u,'[]',digest,1,
      'rejected','inbox',1,at_time,at_time+interval '1 hour',at_time+interval '5 seconds');
  INSERT INTO approval_grants(id,tenant_id,org_id,approval_request_id,action_index,run_id,tool_call_id,
    resource_key,call_name,args_digest,risk_tier,subject_user_id,status,created_at,expires_at,decided_at,decided_by)
    VALUES(gen_random_uuid(),t,o,aid,0,rid,'mail','mail:send','send_mail',digest,2,u,'rejected',
      at_time,at_time+interval '1 hour',at_time+interval '5 seconds',u);
END;
$history$;
"""


if __name__ == "__main__":
    main()
