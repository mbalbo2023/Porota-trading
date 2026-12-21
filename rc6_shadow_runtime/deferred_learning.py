"""Deferred prospective SHADOW capture/replay. Never an admission authority.

Capture native bounded reader results, not a historical DB requery. This module
does not schedule or call a provider; its caller owns the PAPER phase guard,
explicit planned cuts and one exclusive SHADOW writer.
"""
from __future__ import annotations
import fcntl, hashlib, json, os, re, sqlite3, stat, shutil, time, zlib
from pathlib import Path
from rc6_performance.common import canonical, stamp
from . import entry_signals as entry, lab

CAP_BYTES = 8*1024**2
TOTAL_BYTES = 128*1024**2
PHYSICAL_BYTES = 192*1024**2
FREE_FLOOR_BYTES = 2*1024**3 + 2*PHYSICAL_BYTES
MAX_CUTS = 2048
# Retained immutable epochs never auto-delete. 20 completed + 1 current
# under measured capacity; explicit external custody required before pruning.
MAX_EPOCHS = 21
TABLES_ENTRY = ('decision_evidence_snapshots','market_snapshots')
SCHEMA = 'rc6.deferred-learning-cut.v1'
ZERO = '0'*64

def pack(x):
    # Do not round-trip bytes or arbitrary Python values through default=str.
    return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()

def sha(b): return hashlib.sha256(b).hexdigest()
def require(test, message):
    if not test: raise ValueError(message)
ANCHOR_COLUMNS = {
    "decision_evidence_snapshots": ("decision_key", "captured_at", "payload_sha256"),
    "market_snapshots": ("id", "source", "symbol", "observed_at"),
    "paper_positions": ("paper_id", "opened_at"),
}

class CaptureBytes:
    def __init__(self, limit=CAP_BYTES, deadline=None):
        self.limit = limit
        self.deadline=deadline
        self.used = 0
    def charge(self, row):
        require(self.deadline is None or time.monotonic()<self.deadline, "DEFERRED_CAPTURE_DEADLINE")
        value = dict(row)
        require(all(v is None or type(v) in (int,float,str) for v in value.values()),
                "DEFERRED_NATIVE_ROW_TYPE")
        self.used += len(pack(value)) + 64
        require(self.used <= self.limit, "DEFERRED_PREMATERIALIZATION_BYTE_CAP")


class CaptureReadGuard:
    """Capture-only checks, inside the same native WAL snapshot."""
    def __init__(self, budget, previous):
        self.budget=budget
        self.previous=previous or {}
        self.anchors={}
    @staticmethod
    def anchor(connection,table,rowid):
        if rowid == 0:
            return None
        cols=ANCHOR_COLUMNS[table]
        expressions=[f'CASE WHEN length(CAST("{k}" AS BLOB))<=1024 THEN "{k}" END' for k in cols]
        found=connection.execute(f'SELECT {",".join(expressions)} FROM "{table}" WHERE rowid=?',(rowid,)).fetchone()
        require(found is not None and all(v is not None and type(v) in (int,str) for v in found),
                "DEFERRED_RETENTION_ANCHOR_UNAVAILABLE")
        return sha(pack(list(found)))
    def note(self,c,table,cursor,tail):
        self.anchors[table]={"cursor":cursor,"cursor_sha":self.anchor(c,table,cursor),
                             "tail":tail,"tail_sha":self.anchor(c,table,tail)}
    def bootstrap(self,c,tails,missing):
        require(not self.previous and not missing,"DEFERRED_UNEXPECTED_BOOTSTRAP")
        for table,tail in tails.items():
            self.note(c,table,tail,tail)
    def read_batch(self,c,table,statement,cursor,tail,limit):
        prior=self.previous.get(table)
        require(prior is not None and prior["cursor"]==cursor and prior["tail"]<=tail,
                "DEFERRED_RETENTION_WATERMARK_MISSING")
        require(self.anchor(c,table,cursor)==prior["cursor_sha"] and
                self.anchor(c,table,prior["tail"])==prior["tail_sha"],
                "DEFERRED_RETENTION_ANCHOR_CHANGED")
        batch=[]
        for row in statement:
            self.budget.charge(row)
            require(row["_rowid"]==cursor+len(batch)+1,"DEFERRED_NATIVE_ROWID_GAP")
            batch.append(row)
        require(len(batch)<=limit+1 and (len(batch)>limit or cursor+len(batch)==tail),
                "DEFERRED_NATIVE_ROWID_GAP")
        self.note(c,table,cursor+min(len(batch),limit),tail)
        return batch


class HandoffReadGuard(CaptureReadGuard):
    """Record same-snapshot anchors at a *successful incumbent* native cut.

    Handoff is not a historical reconstruction. Do not enable deferral unless
    both anchors and the incumbent checkpoint commit have been verified.
    """
    def __init__(self):
        super().__init__(None,{})
        self.valid=True
    def note(self,c,table,cursor,tail):
        try:
            super().note(c,table,cursor,tail)
        except (ValueError,sqlite3.Error,TypeError):
            self.valid=False
    def bootstrap(self,c,tails,missing):
        if missing:
            self.valid=False
            return
        for table,tail in tails.items():
            self.note(c,table,tail,tail)
    def read_batch(self,c,table,statement,cursor,tail,limit):
        batch=list(statement)  # exact incumbent native result and bounds
        end=batch[min(len(batch),limit)-1]['_rowid'] if batch else cursor
        self.note(c,table,end,tail)
        return batch

def handoff_seed(entry_guard, lab_guard, entry_state, lab_state):
    """Return verified exact state/anchors or fail without activating deferral."""
    require(entry_guard.valid and lab_guard.valid,'DEFERRED_HANDOFF_ANCHOR_UNVERIFIED')
    seed={'entry':entry_state,'lab':lab_state}
    anchors={'entry':entry_guard.anchors,'lab':lab_guard.anchors}
    require(entry_state.get('schema')==entry.SCHEMA and
            entry_state.get('checkpoint_sha256')==entry._fingerprint(entry_state) and
            lab_state.get('schema')==lab.SCHEMA and
            lab_state.get('checkpoint_sha256')==lab._checkpoint_hash(lab_state) and
            entry_state['source_key']==lab_state['source_key'] and
            entry_state['last_as_of']==lab_state['last_as_of'],'DEFERRED_HANDOFF_STATE_INVALID')
    for role,checkpoint in seed.items():
        require({k:v['cursor'] for k,v in anchors[role].items()}==checkpoint['cursors'],
                'DEFERRED_HANDOFF_CURSOR_MISMATCH')
    return seed,anchors


def decode(blob, digest, limit):
    require(isinstance(blob, bytes) and len(blob)<=limit and sha(blob)==digest,'DEFERRED_PAYLOAD_INTEGRITY')
    return json.loads(blob)
def encode_cut(raw):
    require(len(raw)<=CAP_BYTES,"DEFERRED_CUT_PAYLOAD_CAP")
    compressed=b"Z1"+zlib.compress(raw,1)
    return compressed if len(compressed)<len(raw) else raw


def decode_cut(blob,digest):
    require(isinstance(blob,bytes) and len(blob)<=CAP_BYTES,"DEFERRED_PAYLOAD_INTEGRITY")
    if blob.startswith(b"Z1"):
        try:
            d=zlib.decompressobj()
            expanded=d.decompress(blob[2:],CAP_BYTES+1)
            require(d.eof and not d.unused_data and not d.unconsumed_tail and len(expanded)<=CAP_BYTES,
                    "DEFERRED_PAYLOAD_INTEGRITY")
        except zlib.error:
            raise ValueError("DEFERRED_PAYLOAD_INTEGRITY") from None
        return decode(expanded,digest,CAP_BYTES)
    return decode(blob,digest,CAP_BYTES)


def cursor_state(checkpoint):
    return {'source_key':checkpoint['source_key'],'cursors':checkpoint['cursors']} if checkpoint else None
def predict(source_key, tails, rows, prior):
    if not prior:
        return {'source_key':source_key,'cursors':dict(tails)}
    require(source_key==prior['source_key'] and set(tails)==set(prior['cursors']) and set(rows)==set(tails),'DEFERRED_SOURCE_REPLACED_OR_SCHEMA_CHANGED')
    cursors=dict(prior['cursors'])
    for table,batch in rows.items():
        ids=[row['_rowid'] for row in batch]
        require(all(type(x) is int and cursors[table]<x<=tails[table] for x in ids) and ids==sorted(set(ids)) and tails[table]>=cursors[table], 'DEFERRED_CURSOR_REVERSAL_OR_INTEGRITY')
        if ids:cursors[table]=ids[-1]
    return {'source_key':source_key,'cursors':cursors}

class Journal:
    def __init__(self,path,*,binding,entry_config=None,lab_config=None,row_limit=200,seed=None,seed_anchors=None, protected=(),resume=False):
        path=Path(path).absolute()
        require(path.name=='shadow-cuts.sqlite' and path.parent.is_dir() and
                not any(p.is_symlink() for p in (path,*path.parents)),
                'DEFERRED_PATH_UNVERIFIED')
        require(bool(protected),'DEFERRED_PROTECTED_INPUTS_REQUIRED')
        require(all(not (path.resolve()==Path(p).resolve() or Path(p).resolve().is_relative_to(path.parent.resolve()))
                    for p in protected if p is not None),'DEFERRED_OUTPUT_MUST_BE_SEPARATE')
        owner=path.parent.stat()
        require(owner.st_uid==os.geteuid() and stat.S_IMODE(owner.st_mode)==0o700,
                'DEFERRED_PRIVATE_DIRECTORY_REQUIRED')
        # One exclusive owner for capture, status progression and replay across
        # processes. Hold it until close; no PAPER lock or source transaction.
        fd=os.open(path.parent/"deferred-writer.lock",os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
        self._lock_fd=fd
        try:
            st=os.fstat(fd)
            require(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.geteuid() and not st.st_mode&0o077,
                    "DEFERRED_WRITER_LOCK_UNVERIFIED")
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("DEFERRED_SINGLE_WRITER_BUSY") from None
            for candidate in (path,*(Path(str(path)+suffix) for suffix in ('-journal','-wal','-shm'))):
                if candidate.exists() or candidate.is_symlink():
                    st=candidate.lstat()
                    require(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.geteuid()
                            and not st.st_mode&0o077,'DEFERRED_PRIVATE_FILE_REQUIRED')
            if path.exists() and path.stat().st_size:
                # Never open an unrelated SQLite file writable, even if it happens
                # to bear the expected basename in a private directory.
                reader=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.05)
                try:
                    reader.execute("PRAGMA query_only=ON")
                    names={r[0] for r in reader.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 8")}
                    require(names=={'binding','cuts','progress','capture_attempt','last_report','bridge'},'DEFERRED_FOREIGN_DATABASE')
                finally:
                    reader.close()
            if not path.exists():
                create_fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                os.close(create_fd)
            require(type(row_limit) is int and 1<=row_limit<=500,'DEFERRED_ROW_LIMIT')
            require(isinstance(binding,dict) and all(re.fullmatch(r"[a-f0-9]{40}",str(binding.get(x))) for x in ('source_sha','source_tree'))
                    and isinstance(binding.get('session'),str) and bool(binding.get('source_identity'))
                    and bool(binding.get('runtime_configuration')),'DEFERRED_BINDING_INVALID')
            self.path=path
            self.protected=tuple(Path(p).resolve() for p in protected if p is not None)
            self.db=sqlite3.connect(path,timeout=.2)
            self.db.execute('PRAGMA trusted_schema=OFF')
            self.db.execute('PRAGMA busy_timeout=200')
            self.db.execute('PRAGMA mmap_size=0')
            self.db.execute('PRAGMA cache_size=-4096')
            page_size=self.db.execute('PRAGMA page_size').fetchone()[0]
            require(self.db.execute('PRAGMA page_count').fetchone()[0]*page_size<=PHYSICAL_BYTES,'DEFERRED_PHYSICAL_CAP')
            self.db.execute('PRAGMA max_page_count='+str(PHYSICAL_BYTES//page_size))
            self.db.execute('PRAGMA journal_mode=DELETE')
            self.db.execute('PRAGMA synchronous=FULL')
            if resume:
                old=self.db.execute('SELECT blob,sha FROM binding WHERE id=1').fetchone()
                require(old is not None,'DEFERRED_RESUME_BINDING_MISSING')
                stored=decode(*old,entry.MAX_CHECKPOINT_BYTES+lab.MAX_CHECKPOINT_BYTES+65536)
                require(stored.get('schema')==SCHEMA and all(stored['binding'].get(k)==v for k,v in binding.items()),'DEFERRED_RESUME_BINDING_CHANGED')
                binding=stored['binding'];seed=stored['seed'];seed_anchors=stored['seed_anchors']
                entry_config=stored['entry_config'];lab_config=stored['lab_config'];row_limit=stored['row_limit']
            self.db.executescript('''
              CREATE TABLE IF NOT EXISTS binding(id INTEGER PRIMARY KEY CHECK(id=1),blob BLOB,sha TEXT);
              CREATE TABLE IF NOT EXISTS cuts(seq INTEGER PRIMARY KEY,blob BLOB,sha TEXT,nbytes INTEGER,raw_nbytes INTEGER);
              CREATE TABLE IF NOT EXISTS progress(id INTEGER PRIMARY KEY CHECK(id=1),seq INTEGER,head TEXT,blob BLOB,sha TEXT);
              CREATE TABLE IF NOT EXISTS capture_attempt(id INTEGER PRIMARY KEY CHECK(id=1),seq INTEGER,at TEXT,reason TEXT);
              CREATE TABLE IF NOT EXISTS last_report(id INTEGER PRIMARY KEY CHECK(id=1),seq INTEGER,blob BLOB,sha TEXT);
              CREATE TABLE IF NOT EXISTS bridge(id INTEGER PRIMARY KEY CHECK(id=1),head TEXT,seal_sha TEXT);
            ''')
            # Freeze resolved settings, including environment defaults, at session registration.
            resolved,_=lab._settings(lab_config)
            seed=seed or {'entry':None,'lab':None}
            require(set(seed)=={'entry','lab'} and bool(seed['entry'])==bool(seed['lab']),'DEFERRED_SEED_UNVERIFIED')
            require(not seed['entry'] or (isinstance(seed_anchors,dict) and set(seed_anchors)=={'entry','lab'}),
                    'DEFERRED_SEED_ANCHOR_REQUIRED')
            require(seed['entry'] or not seed_anchors,'DEFERRED_SEED_ANCHOR_CONTRADICTION')
            meta={'schema':SCHEMA,'binding':binding,'entry_config':entry_config or {},'lab_config':resolved,'row_limit':row_limit,
                  'seed':seed,'seed_anchors':seed_anchors or {}}
            raw=pack(meta)
            require(len(raw)<=entry.MAX_CHECKPOINT_BYTES+lab.MAX_CHECKPOINT_BYTES+65536,'DEFERRED_META_CAP')
            old=self.db.execute('SELECT blob,sha FROM binding WHERE id=1').fetchone()
            if old:
                require(decode(*old,entry.MAX_CHECKPOINT_BYTES+lab.MAX_CHECKPOINT_BYTES+65536)==meta,'DEFERRED_BINDING_CHANGED')
            else:
                with self.db:
                    self.db.execute('INSERT INTO binding VALUES(1,?,?)',(raw,sha(raw)))
                    initial=pack(seed)
                    self.db.execute('INSERT INTO progress VALUES(1,0,?,?,?)',(ZERO,initial,sha(initial)))
            self.meta=meta
            self.meta_sha=sha(raw)
            self.base_sequence=binding.get('base_producer_sequence',0)
            require(type(self.base_sequence) is int and self.base_sequence>=0,'DEFERRED_BASE_SEQUENCE_INVALID')
        except BaseException:
            if hasattr(self,"db"):
                self.db.close()
            os.close(fd)
            self._lock_fd=None
            raise
    def close(self):
        try:
            self.db.close()
        finally:
            if self._lock_fd is not None:
                os.close(self._lock_fd)
                self._lock_fd=None
    def _head(self):
        require(self._lock_fd is not None,"DEFERRED_WRITER_LOCK_REQUIRED")
        return self.db.execute('SELECT seq,sha FROM cuts ORDER BY seq DESC LIMIT 1').fetchone() or (0,ZERO)
    def _last(self):
        row=self.db.execute('SELECT seq,blob,sha FROM cuts ORDER BY seq DESC LIMIT 1').fetchone()
        if row:
            seq,b,h=row
            return seq,h,decode_cut(b,h)
        return 0,ZERO,None
    def mark_missed(self,planned_sequence,at,reason):
        """Explicit typed incomplete epoch, never recover a past snapshot by requery."""
        require(reason in ('DEFERRED_PLANNED_CUT_GAP','DEFERRED_CAPTURE_GUARD','DEFERRED_CAPTURE_WINDOW_EXHAUSTED',
                           'DEFERRED_CAPTURE_SOURCE_UNVERIFIED','DEFERRED_DISK_RESERVE','DEFERRED_CUT_CAP','DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED'),
                'DEFERRED_MISSED_REASON_INVALID')
        seq,=self.db.execute('SELECT COALESCE(MAX(seq),0) FROM cuts').fetchone()
        require(type(planned_sequence) is int and planned_sequence>=self.base_sequence+seq+1,'DEFERRED_PLANNED_CUT_INVALID')
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO capture_attempt VALUES(1,?,?,?)',
                            (seq+1,stamp(at).isoformat(),reason))

    def capture(self,database,at,*,planned_sequence,selector_as_of,selector_digest,deadline=None,producer_proof=None):
        """Original observation clock, two native read transactions; no evaluator."""
        at=stamp(at).isoformat()
        require(Path(database).resolve(strict=True) in self.protected,'DEFERRED_SOURCE_NOT_REGISTERED')
        selector_at=stamp(selector_as_of).isoformat()
        deadline=time.monotonic()+5.0 if deadline is None else deadline
        require(stamp(selector_at)<=stamp(at),'DEFERRED_SELECTOR_FROM_FUTURE')
        require(isinstance(selector_digest,str) and re.fullmatch('[a-f0-9]{64}',selector_digest),'DEFERRED_SELECTOR_DIGEST_INVALID')
        seq,head,last=self._last()
        if type(planned_sequence) is int and planned_sequence>self.base_sequence+seq+1:
            self.mark_missed(planned_sequence,at,'DEFERRED_PLANNED_CUT_GAP')
        require(type(planned_sequence) is int and planned_sequence==self.base_sequence+seq+1,'DEFERRED_PLANNED_CUT_GAP')
        if shutil.disk_usage(self.path.parent).free<FREE_FLOOR_BYTES:
            self.mark_missed(planned_sequence,at,'DEFERRED_DISK_RESERVE')
            raise ValueError('DEFERRED_DISK_RESERVE')
        if seq>=MAX_CUTS:
            self.mark_missed(planned_sequence,at,'DEFERRED_CUT_CAP')
            raise ValueError('DEFERRED_CUT_CAP')
        if last:require(stamp(at)>stamp(last['at']),'DEFERRED_CLOCK_NOT_INCREASING')
        if self.meta["binding"].get("producer_epoch"):
            previous_sha=last["producer_proof"]["terminal_sha"] if last else self.meta["binding"].get("base_terminal_sha")
            ok=(isinstance(producer_proof,dict) and producer_proof.get("schema")=="rc6.paper-selector-planned-attempt.v1"
                and producer_proof.get("state")=="COMMITTED" and producer_proof.get("sequence")==planned_sequence
                and producer_proof.get("epoch")==self.meta["binding"]["producer_epoch"]
                and producer_proof.get("prev_terminal_sha")==previous_sha and producer_proof.get("selector_digest")==selector_digest
                and stamp(producer_proof["selector_as_of"])==stamp(selector_at)
                and all(producer_proof.get(k)==self.meta["binding"][k] for k in ("source_sha","source_tree","source_identity","session")))
            if not ok:
                self.mark_missed(planned_sequence,at,"DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED")
                raise ValueError("DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED")
        # A durable pending marker makes a crash/read failure identifiable.
        # Do not silently read a later database state as if it were this cut.
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            require(not self.db.execute('SELECT 1 FROM capture_attempt WHERE id=1').fetchone(),'DEFERRED_PREVIOUS_CAPTURE_UNRESOLVED')
            require(self._head()==(seq,head),'DEFERRED_CONCURRENT_CAPTURE')
            self.db.execute('INSERT INTO capture_attempt VALUES(1,?,?,?)',(seq+1,at,'DEFERRED_RUNNING_OR_INTERRUPTED'))
        try:
            prior=last['after'] if last else {k:cursor_state(v) for k,v in self.meta['seed'].items()}
            lim=self.meta['row_limit']
            ep=prior['entry'];lp=prior['lab']
            anchors=last['anchors'] if last else self.meta['seed_anchors']
            require(time.monotonic()<deadline,"DEFERRED_CAPTURE_DEADLINE")
            budget=CaptureBytes(deadline=deadline)
            eg=CaptureReadGuard(budget,anchors.get('entry'))
            lg=CaptureReadGuard(budget,anchors.get('lab'))
            e=entry._read_rows(database,as_of=at,tables=TABLES_ENTRY,
               cursors=(ep or {}).get('cursors'),source_key=(ep or {}).get('source_key'),row_limit=lim,_capture=eg)
            require(time.monotonic()<deadline,'DEFERRED_CAPTURE_DEADLINE')
            l=lab._read(database,stamp(at),lp,lim,_capture=lg)
            require(not e['missing_tables'],'DEFERRED_ENTRY_TABLE_MISSING')
            require(bool(e['bootstrap'])==not_bool(ep) and bool(not l[2])==not_bool(lp),'DEFERRED_UNEXPECTED_BOOTSTRAP')
            # Bind the two original sequential source observations to the same DB identity.
            require(e['source_key']==l[0],'DEFERRED_SOURCE_CHANGED_DURING_CUT')
            after={'entry':predict(e['source_key'],e['tails'],e['rows'],ep),
                   'lab':predict(l[0],l[1],l[2],lp)}
            body={'schema':SCHEMA,'seq':seq+1,'prev_sha':head,'at':at,'meta_sha':self.meta_sha,
                  'prior':prior,'after':after,'entry':e,'lab':l,'selector_as_of':selector_at,
                  'anchors':{'entry':eg.anchors,'lab':lg.anchors},'selector_digest':selector_digest,
                  'producer_proof':producer_proof}
            require(time.monotonic()<deadline,'DEFERRED_CAPTURE_DEADLINE')
            raw=pack(body)
            require(time.monotonic()<deadline,'DEFERRED_CAPTURE_DEADLINE')
            require(len(raw)<=CAP_BYTES,'DEFERRED_CUT_PAYLOAD_CAP')
            stored=encode_cut(raw)
            require(time.monotonic()<deadline,'DEFERRED_CAPTURE_DEADLINE')
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                require(self._head()==(seq,head),'DEFERRED_CONCURRENT_CAPTURE')
                used=self.db.execute('SELECT COALESCE(SUM(nbytes),0) FROM cuts').fetchone()[0]
                require(used+len(stored)<=TOTAL_BYTES,'DEFERRED_TOTAL_PAYLOAD_CAP')
                self.db.execute('INSERT INTO cuts VALUES(?,?,?,?,?)',(seq+1,stored,sha(raw),len(stored),len(raw)))
                require(self.db.execute('DELETE FROM capture_attempt WHERE id=1 AND seq=? AND at=?',(seq+1,at)).rowcount==1,'DEFERRED_CAPTURE_ATTEMPT_CHANGED')
        except Exception as error:
            # Preserve the unresolved attempt. Whitelist only this component's
            # machine errors; no raw SQL, source payload or exception text.
            reason=str(error)
            known = {'DEFERRED_RETENTION_ANCHOR_UNAVAILABLE','DEFERRED_RETENTION_WATERMARK_MISSING',
                     'DEFERRED_RETENTION_ANCHOR_CHANGED','DEFERRED_NATIVE_ROWID_GAP',
                     'DEFERRED_PREMATERIALIZATION_BYTE_CAP','DEFERRED_CUT_PAYLOAD_CAP','DEFERRED_TOTAL_PAYLOAD_CAP','DEFERRED_CAPTURE_DEADLINE',
                     'DEFERRED_UNEXPECTED_BOOTSTRAP','DEFERRED_SOURCE_CHANGED_DURING_CUT','DEFERRED_ENTRY_TABLE_MISSING'}
            if reason not in known:
                reason='DEFERRED_CAPTURE_SOURCE_UNVERIFIED'
            with self.db:
                self.db.execute('UPDATE capture_attempt SET reason=? WHERE id=1 AND seq=?',(reason,seq+1))
            raise
        return seq+1
    def replay_one(self,*,guard,generated_at):
        """Offline test replay. No source connection; atomic checkpoint + cursor."""
        require(callable(guard) and guard() is True,'DEFERRED_POSTCLOSE_GUARD')
        generated=stamp(generated_at).isoformat()
        seq,head,b,h=self.db.execute('SELECT seq,head,blob,sha FROM progress WHERE id=1').fetchone()
        prior=decode(b,h,entry.MAX_CHECKPOINT_BYTES+lab.MAX_CHECKPOINT_BYTES+65536)
        row=self.db.execute('SELECT seq,blob,sha FROM cuts WHERE seq=?',(seq+1,)).fetchone()
        if not row:
            require(not self.db.execute('SELECT 1 FROM cuts WHERE seq>? LIMIT 1',(seq,)).fetchone(),'DEFERRED_CUT_GAP')
            require(not self.db.execute('SELECT 1 FROM capture_attempt WHERE id=1').fetchone(),'DEFERRED_PREVIOUS_CAPTURE_UNRESOLVED')
            return None
        next_seq,blob,cut_hash=row
        c=decode_cut(blob,cut_hash)
        require(c['seq']==next_seq and c['prev_sha']==head and c['schema']==SCHEMA and c['meta_sha']==self.meta_sha,'DEFERRED_CHAIN_MISMATCH')
        require(c['prior']=={k:cursor_state(v) for k,v in prior.items()},'DEFERRED_CAPTURE_REPLAY_CURSOR_MISMATCH')
        require(stamp(generated)>=stamp(c['at']),'DEFERRED_PUBLICATION_CLOCK_REVERSED')
        # Trust only the journal source payload, never current mutable ledger data.
        def entry_read(database,**kwargs):
            require(stamp(kwargs['as_of'])==stamp(c['at']) and kwargs['row_limit']==self.meta['row_limit'] and tuple(kwargs['tables'])==TABLES_ENTRY,'DEFERRED_ENTRY_READER_CALL_MISMATCH')
            wanted=c['prior']['entry'] or {}
            require(kwargs['source_key']==wanted.get('source_key') and kwargs['cursors']==wanted.get('cursors'),'DEFERRED_ENTRY_READER_CURSOR_MISMATCH')
            return c['entry']
        def lab_read(database,at,previous,row_limit):
            require(stamp(at)==stamp(c['at']) and row_limit==self.meta['row_limit'] and cursor_state(previous)==c['prior']['lab'],'DEFERRED_LAB_READER_CALL_MISMATCH')
            return tuple(c['lab'])
        er,ec=entry.evaluate_runtime_entry_signals(None,as_of=c['at'],previous=prior['entry'],
            row_limit=self.meta['row_limit'],registry_config=self.meta['entry_config'],_source_reader=entry_read)
        require(guard() is True,'DEFERRED_POSTCLOSE_GUARD')
        lr,lc=lab.evaluate_runtime_lab(None,as_of=c['at'],previous=prior['lab'],
            row_limit=self.meta['row_limit'],runtime_config=self.meta['lab_config'],_source_reader=lab_read)
        states={'entry':ec,'lab':lc}
        require({k:cursor_state(v) for k,v in states.items()}==c['after'],'DEFERRED_REPLAY_POST_CURSOR_MISMATCH')
        require(all(v['last_as_of']==c['at'] for v in states.values()),'DEFERRED_REPLAY_CLOCK_MISMATCH')
        raw=pack(states)
        require(len(raw)<=entry.MAX_CHECKPOINT_BYTES+lab.MAX_CHECKPOINT_BYTES+65536,'DEFERRED_REPLAY_STATE_CAP')
        report=pack({'entry':er,'lab':lr,'effective_as_of':c['at'],'generated_at':generated,
                     'selector_as_of':c['selector_as_of'],'selector_digest':c['selector_digest'],'mode':'SHADOW','entry_authority':False,
                     'decision_effect':'NONE','provider_requests':0,'real_orders_sent':0})
        require(len(report)<=CAP_BYTES,'DEFERRED_REPORT_CAP')
        require(guard() is True,'DEFERRED_POSTCLOSE_GUARD')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            updated=self.db.execute('UPDATE progress SET seq=?,head=?,blob=?,sha=? WHERE id=1 AND seq=? AND head=?',(next_seq,cut_hash,raw,sha(raw),seq,head))
            require(updated.rowcount==1,'DEFERRED_CONCURRENT_REPLAY')
            self.db.execute('INSERT OR REPLACE INTO last_report VALUES(1,?,?,?)',(next_seq,report,sha(report)))
        return er,lr,states

    def mark_bridge(self, *, head,seal_sha):
        require(isinstance(head,str) and re.fullmatch("[a-f0-9]{64}",head)
                and isinstance(seal_sha,str) and re.fullmatch("[a-f0-9]{64}",seal_sha),
                "DEFERRED_CLOSE_BRIDGE_DIGEST_INVALID")
        seq,actual=self.db.execute("SELECT seq,head FROM progress WHERE id=1").fetchone()
        require(actual==head and seq==self._head()[0],"DEFERRED_CLOSE_BRIDGE_CURSOR_MISMATCH")
        with self.db:
            old=self.db.execute("SELECT head,seal_sha FROM bridge WHERE id=1").fetchone()
            require(not old or old==(head,seal_sha),"DEFERRED_CLOSE_BRIDGE_CHANGED")
            self.db.execute("INSERT OR IGNORE INTO bridge VALUES(1,?,?)",(head,seal_sha))

    @staticmethod
    def peek_binding(path):
        """Bounded read-only metadata, no state/captured rows returned."""
        path=Path(path).absolute()
        require(not any(p.is_symlink() for p in (path,*path.parents)) and path.is_file(),
                "DEFERRED_PRIVATE_FILE_REQUIRED")
        st=path.lstat()
        require(st.st_nlink==1 and st.st_uid==os.geteuid() and not st.st_mode&0o077,
                "DEFERRED_PRIVATE_FILE_REQUIRED")
        db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.05)
        try:
            db.execute("PRAGMA query_only=ON")
            row=db.execute("SELECT blob,sha FROM binding WHERE id=1").fetchone()
            meta=decode(*row,entry.MAX_CHECKPOINT_BYTES+lab.MAX_CHECKPOINT_BYTES+65536)
            require(meta["schema"]==SCHEMA,"DEFERRED_BINDING_INVALID")
            return meta["binding"]
        finally:
            db.close()

    @staticmethod
    def bridge_exists(path):
        # Unknown/corrupt is an error, not consensus that an epoch is inactive.
        Journal.peek_binding(path)
        path=Path(path).absolute()
        db=sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.05)
        try:
            db.execute("PRAGMA query_only=ON")
            bridge=db.execute("SELECT head,seal_sha FROM bridge WHERE id=1").fetchone()
            if bridge is None:
                return False
            seq,head,blob,h=db.execute("SELECT seq,head,blob,sha FROM progress WHERE id=1").fetchone()
            latest=db.execute("SELECT seq,sha FROM cuts ORDER BY seq DESC LIMIT 1").fetchone() or (0,ZERO)
            count=db.execute("SELECT COUNT(*) FROM cuts").fetchone()[0]
            require(seq==count==latest[0] and head==latest[1]==bridge[0]
                    and all(re.fullmatch("[a-f0-9]{64}",x) for x in bridge)
                    and not db.execute("SELECT 1 FROM capture_attempt WHERE id=1").fetchone(),
                    "DEFERRED_CLOSE_BRIDGE_UNVERIFIED")
            states=decode(blob,h,entry.MAX_CHECKPOINT_BYTES+lab.MAX_CHECKPOINT_BYTES+65536)
            require(all(states.values()),"DEFERRED_CLOSE_BRIDGE_STATE_MISSING")
            return True
        finally:
            db.close()

    def resume_checkpoint(self, *, final_planned_sequence,final_terminal_sha=None):
        state=self.status()
        require(state["last_planned_sequence"]==final_planned_sequence and not state["backlog"]
                and state["unresolved_sequence"] is None and state["status"]=="DEFERRED_PREFIX_REPLAYED",
                "DEFERRED_CLOSE_NOT_RECONCILED")
        if self.meta["binding"].get("producer_epoch"):
            _,_,last=self._last()
            terminal=last["producer_proof"]["terminal_sha"] if last else self.meta["binding"]["base_terminal_sha"]
            require(terminal==final_terminal_sha,"DEFERRED_CLOSE_TERMINAL_MISMATCH")
        seq,head,blob,h=self.db.execute("SELECT seq,head,blob,sha FROM progress WHERE id=1").fetchone()
        seed=decode(blob,h,entry.MAX_CHECKPOINT_BYTES+lab.MAX_CHECKPOINT_BYTES+65536)
        require(seq==state["processed"],"DEFERRED_CLOSE_CURSOR_CHANGED")
        return seed,head

    def _unprocessed_clock(self,seq):
        row=self.db.execute('SELECT blob,sha FROM cuts WHERE seq=?',(seq,)).fetchone()
        return decode_cut(*row)['at'] if row else None

    def status(self):
        captured=self.db.execute('SELECT COALESCE(MAX(seq),0),COALESCE(SUM(nbytes),0),COUNT(*),COALESCE(SUM(raw_nbytes),0) FROM cuts').fetchone()
        processed,=self.db.execute('SELECT seq FROM progress WHERE id=1').fetchone()
        pending=self.db.execute('SELECT seq,at,reason FROM capture_attempt WHERE id=1').fetchone()
        state=('DEFERRED_CAPTURE_UNRESOLVED' if pending else 'DEFERRED_CUT_GAP' if captured[0]!=captured[2]
               else 'DEFERRED_BACKLOG' if captured[0]>processed else 'DEFERRED_PREFIX_REPLAYED')
        return {'status':state,'captured':captured[0],'processed':processed,'backlog':max(0,captured[0]-processed),
                'bytes':captured[1],'expanded_bytes':captured[3],'payload_limit_bytes':TOTAL_BYTES,
                'free_bytes':shutil.disk_usage(self.path.parent).free,'free_floor_bytes':FREE_FLOOR_BYTES,'planned_base':self.base_sequence,'last_planned_sequence':self.base_sequence+captured[0],
                'unresolved_sequence':self.base_sequence+pending[0] if pending else None,
                'unresolved_reason':pending[2] if pending else None,
                'oldest_unprocessed_at':self._unprocessed_clock(processed+1),
                'session':self.meta['binding']['session'],'source_identity':self.meta['binding']['source_identity'],
                'scope':'PLANNED_CAPTURED_PREFIX_NOT_COMPLETE_UNIVERSE','entry_authority':False,
                'decision_effect':'NONE','provider_requests':0,'real_orders_sent':0}

def not_bool(x): return not bool(x)
