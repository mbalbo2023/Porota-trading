import ast, json, sqlite3, tempfile, pathlib, os, sys, types, contextlib, io
p=pathlib.Path(__file__).with_name('read_wheels_bounded.py')
tree=ast.parse(p.read_text())
observer=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and getattr(n.targets[0],'id','')=='OBSERVER')
with tempfile.TemporaryDirectory() as t:
    dbpath=pathlib.Path(t)/'observ.sqlite'
    db=sqlite3.connect(dbpath)
    db.executescript("""
    CREATE TABLE observer_state(id,mode,real_orders_sent);
    INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
    CREATE TABLE paper_positions(symbol,asset_class,settlement,currency,market,paper_id,opened_at,closed_at,status,close_reason,net_pnl,entry_cost,exit_cost,source,features_json);
    INSERT INTO paper_positions VALUES('GGAL','ACCIONES','CI','ARS','BYMA','fake','2026-12-17T14:00:00+00:00','2026-12-17T15:00:00+00:00','CLOSED','MAX_HOLD','2','1','1','PRODUCTION_PAPER','{}');
    CREATE TABLE paper_fills(id,paper_id,filled_at,side,quantity,price,costs,slippage,source);
    INSERT INTO paper_fills VALUES(1,'fake','2026-12-17T14:00:00+00:00','BUY_SIMULATED','1','100','1','0','PRODUCTION_PAPER');
    INSERT INTO paper_fills VALUES(2,'fake','2026-12-17T15:00:00+00:00','SELL_SIMULATED','1','104','1','0','PRODUCTION_PAPER');
    CREATE TABLE paper_decisions(id,decision_key,decided_at,symbol,action,reason,source,features_json);
    CREATE INDEX idx_decision_hold_session ON paper_decisions(action);
    CREATE INDEX idx_paper_retrospective_intents ON paper_decisions(action);
    CREATE TABLE trade_gate_evaluations(decision_key,symbol,evaluated_at,final_result,reason);
    CREATE TABLE paper_notification_outbox(created_at,state,sent_at,body,event_key,kind);
    INSERT INTO paper_notification_outbox VALUES('2026-12-17T13:30:00+00:00','SENT','2026-12-17T13:30:01+00:00','Admisión PAPER GO · GO_PAPER_SCALPING · 10:30:00 ART.','session-phase:OPEN:2026-12-17','SESSION_PHASE');
    CREATE TABLE paper_daily_risk(currency,state,baseline_equity,evaluated_at,latched_at,day);
    CREATE TABLE universe_cycle_metrics(started_at,finished_at,detail);
    CREATE TABLE paper_family_lifecycle(lifecycle_id,instrument,state,currency,family);
    CREATE TABLE paper_family_lifecycle_events(lifecycle_id,family,to_state,amount,occurred_at);
    CREATE TABLE paper_exit_reader_state(id,heartbeat_at,state,detail);
    INSERT INTO paper_exit_reader_state VALUES(1,'2026-12-20T13:00:00+00:00','WAITING_MARKET','');
    CREATE TABLE paper_supervisor_state(id,heartbeat_at,state);
    INSERT INTO paper_supervisor_state VALUES(1,'2026-12-20T13:00:00+00:00','RUNNING');
    CREATE TABLE paper_future_positions(status,lifecycle_id,symbol,currency,market,settlement,opened_at,closed_at);
    CREATE TABLE paper_cauciones(status);
    CREATE TABLE paper_equity_by_currency(id,currency,measured_at,cash,pending_proceeds,exposure,equity);
    """)
    source_before='a'*40;tree_before='b'*40
    source_now='c'*40;tree_now='d'*40
    verified=lambda sha,tree:json.dumps({'performance_lineage':{'git_sha':sha,'candidate_tree_sha':tree,'source_status':'FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED'}})
    db.execute("INSERT INTO paper_decisions VALUES(1,'X:GGAL:X:ACCIONES:X:X','2026-12-16T15:00:00+00:00','GGAL','BUY','OK','PRODUCTION_PAPER',?)",(verified(source_before,tree_before),))
    db.execute("INSERT INTO paper_decisions VALUES(2,'X:GGAL:X:ACCIONES:X:X','2026-12-17T14:00:00+00:00','GGAL','BUY','OK','PRODUCTION_PAPER',?)",(verified(source_now,tree_now),))
    db.execute("INSERT INTO paper_decisions VALUES(3,'X:GGAL:X:ACCIONES:X:X','2026-12-18T14:00:00+00:00','GGAL','HOLD','WAIT','PRODUCTION_PAPER','{}')")
    db.execute("UPDATE paper_positions SET features_json=? WHERE paper_id='fake'",(verified(source_now,tree_now),))
    db.execute("INSERT INTO paper_future_positions VALUES('CLOSED','future-cross','DLR','ARS','A3','CI','2026-12-15T15:00:00+00:00','2026-12-17T17:00:00+00:00')")
    db.execute("INSERT INTO paper_family_lifecycle VALUES('fund','FCI_X','REDEEMED','ARS','FCI')")
    db.execute("INSERT INTO paper_family_lifecycle_events VALUES('fund','FCI','SUBSCRIBE_REQUESTED','-10','2026-12-15T15:00:00+00:00')")
    db.execute("INSERT INTO paper_family_lifecycle_events VALUES('fund','FCI','REDEEMED','11','2026-12-17T16:00:00+00:00')")
    def scan(sha,tree):
        return json.dumps({"feasible":True,"paper_family_scan":{"source_sha":sha,"source_tree":tree,"complete":True,
          "eligible":{"ACCIONES":20},"selected":{"ACCIONES":2},"reads_started":{"ACCIONES":2},"fresh_pairs":{"ACCIONES":1},
          "scanner_turns":{"ACCIONES":{"ENTRY_EVALUATION":1,"REJECTED":1}},"fresh_pair_identities":[["GGAL","ACCIONES","BYMA","ARS","CI"]],
          "outcomes":"X"*100000},"active_plan":{"iol_dispatch_limit":4,"active_budget":{"status":"FEASIBLE"},"iol_rest_budget":{"scanner_batch_limit":8}}})
    db.execute("INSERT INTO universe_cycle_metrics VALUES('2026-12-16T15:00:00+00:00','2026-12-16T15:00:20+00:00',?)",("prefix "+scan(source_before,tree_before),))
    db.execute("INSERT INTO universe_cycle_metrics VALUES('2026-12-17T15:00:00+00:00','2026-12-17T15:00:20+00:00',?)",("prefix "+scan(source_now,tree_now),))
    db.execute("INSERT INTO universe_cycle_metrics VALUES('2026-12-17T15:00:31+00:00','2026-12-17T15:00:51+00:00',?)",("prefix "+scan(source_now,tree_now),))
    db.commit();db.close()
    modules={'cg_paper_workspace':{'database_path':lambda:dbpath},'rc6_fund_paper_runtime':{'validate_native_lifecycle':lambda *a:dict(state='REDEEMED',entry={'symbol':'FCI_X'},paid='10',realized='1')},'bm_exit_supervisor':{'_iol_reader_proof_error':lambda *a:None}}
    for name,attrs in modules.items():
        m=types.ModuleType(name);m.__dict__.update(attrs);sys.modules[name]=m
    sys.argv=['probe',source_now,tree_now,'2026-12-16','2026-12-18','2026-12-16T22:26:34+00:00','all']
    for k,v in [('POROTA_BUILD_SHA',source_now),('POROTA_CANDIDATE_TREE_SHA',tree_now),('POROTA_RC6_MARKET_PROVIDER','IOL_REST')]:os.environ[k]=v
    os.nice=lambda *_:None
    dest=io.StringIO()
    with contextlib.redirect_stdout(dest):
        exec(compile(observer,'observer','exec'),{})
    out=json.loads(dest.getvalue())
    assert len(out['days'])==3 and out['real_orders_sent']==0
    for day in out['days']:
        for k in ('ledger','decisions','opening_risk','scanner','fund_events'):
            assert day[k]['status']=='OBSERVED',(k,day[k])
    assert out['days'][1]['ledger']['summary'][0]['net']=='2'
    assert out['days'][1]['ledger']['fills'][0]['install_relation']=='AFTER_CURRENT_INSTALL'
    assert out['days'][1]['opening_risk']['opening_notification']['gate'][0]=='GO'
    assert out['days'][0]['ledger']['summary']==out['days'][2]['ledger']['summary']==[]
    assert out['days'][0]['decisions']['intents'][0]['recorded_lineage']['sha']==source_before
    assert out['days'][0]['decisions']['intents'][0]['recorded_lineage']['matches_observed_runtime'] is False
    assert out['days'][0]['decisions']['intents'][0]['install_relation']=='BEFORE_CURRENT_INSTALL'
    assert out['days'][1]['decisions']['intents'][0]['recorded_lineage']['matches_observed_runtime'] is True
    assert out['days'][2]['decisions']['hold_by_key_component_and_reason'][0]['source_status']=='NO_VERIFICADO'
    assert len(out['days'][0]['ledger']['futures_intervals'])==len(out['days'][1]['ledger']['futures_intervals'])==1
    assert out['days'][2]['ledger']['futures_intervals']==[]
    assert len(out['days'][0]['fund_events']['active_at_start'])==len(out['days'][1]['fund_events']['active_at_start'])==1
    assert out['days'][2]['fund_events']['active_at_start']==[]
    assert out['funds_current']['status']==out['exit_current']['status']==out['marks_current']['status']=='OBSERVED'
    old=out['days'][0]['scanner']['by_recorded_release'][0]
    new=out['days'][1]['scanner']['by_recorded_release'][0]
    assert old['sha']==source_before and old['families']['ACCIONES']['selected']==2
    assert new['sha']==source_now and new['cycles']==2 and new['families']['ACCIONES']['selected']==4
    assert new['families']['ACCIONES']['distinct_fresh_keys']==1 and new['last']['dispatch_limit']==4
    assert out['days'][1]['scanner']['projected_chars']<2000
    sys.argv[-1]='remaining'
    dest=io.StringIO()
    with contextlib.redirect_stdout(dest):
        exec(compile(observer,'observer','exec'),{})
    retry=json.loads(dest.getvalue())
    assert all('ledger' not in day and 'decisions' not in day and day['scanner']['status']=='OBSERVED' for day in retry['days'])
    assert 'funds_current' not in retry and retry['days'][1]['scanner']==out['days'][1]['scanner']
    print('Synthetic local schema/empty-day/GO/ledger/EXIT/projected scanner/remaining-only success')
