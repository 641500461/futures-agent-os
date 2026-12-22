INSERT INTO fao.grok_simulation_account
(account_id,initial_cash,cash,config,config_sha256,created_at,updated_at)
VALUES ('00000000-0000-7636-a58b-971d39e5c4f2',100,100,'{}','fixture',now(),now());
INSERT INTO fao.grok_simulation_order
(order_id,account_id,request_key,request_sha256,plan_id,plan_sha256,instrument,direction,
 quantity,filled_quantity,multiplier,margin_ratio,fee_basis,fee_value,close_fee_basis,close_fee_value,
 stop_price,risk_policy_ref,risk_policy_version,risk_policy_sha256,accepted_at,expires_at,status,
 rule_id,rule_version,snapshot_sha256,source_ref)
SELECT gen_random_uuid(),account_id,'fixture-' || i,'fixture',gen_random_uuid(),'fixture','DCE.LH2701',
 'LONG',1,1,1,1,'fixture',0,'fixture',0,1,'fixture',1,'fixture',now(),now(),'FILLED',
 gen_random_uuid(),1,'fixture','fixture'
FROM fao.grok_simulation_account CROSS JOIN generate_series(1,12) i;
INSERT INTO fao.grok_simulation_market_event
SELECT order_id,'fixture',gen_random_uuid(),'fixture',instrument,now(),now(),now(),'fixture','CONSUMED','fixture'
FROM fao.grok_simulation_order;
INSERT INTO fao.grok_simulation_fill
SELECT gen_random_uuid(),order_id,order_id,instrument,'LONG',1,1,0,now(),rule_id,1,'fixture','fixture'
FROM fao.grok_simulation_order;
INSERT INTO fao.grok_simulation_ledger
SELECT gen_random_uuid(), account_id,fill_id,'FEE',0,'CNY',now()
FROM fao.grok_simulation_fill CROSS JOIN fao.grok_simulation_account;
INSERT INTO fao.grok_simulation_ledger
SELECT gen_random_uuid(), account_id,fill_id,'REALIZED_PNL',1,'CNY',now()
FROM fao.grok_simulation_fill CROSS JOIN fao.grok_simulation_account LIMIT 6;
INSERT INTO fao.arch_producer_binding
SELECT account_id,'main-lh-i-simulation','internal-main',
 'effe70c64e69c5419722cd201cebd10d5b563dce36d956e64efa6ff0c24ec666',5,'ACTIVE','fixture',now()
FROM fao.grok_simulation_account;
INSERT INTO fao.grok_operator_control(singleton,paused,updated_at,request_id)
VALUES(TRUE,FALSE,now(),'fixture');
