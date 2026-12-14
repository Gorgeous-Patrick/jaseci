"""Diagnostic-only socket phase and current-thread CPU observation.

No changed SQL/socket options/waits. Buffers flush through the existing
post-response observer; setup/postverify are excluded by server generation.
"""
import hashlib,json,os,socket,sys,threading,time
from pathlib import Path

class SocketProbe:
    def __init__(self, raw, local): self.raw,self.local=raw,local
    def __getattr__(self, key):return getattr(self.raw,key)
    def _call(self,kind,fn,*a,**kw):
        state=getattr(self.local,'state',None)
        if state is None:return fn(*a,**kw)
        start=time.perf_counter_ns();cpu=time.thread_time_ns()
        if kind=='send' and state['first_send_ns'] is None:
            state['first_send_ns']=start;state['first_send_cpu_ns']=cpu
        try:
            result=fn(*a,**kw)
            if kind=='recv':state['recv_bytes']+=len(result)
            elif a:state['send_bytes']+=len(a[0])
            return result
        finally:
            elapsed=time.perf_counter_ns()-start;elapsed_cpu=time.thread_time_ns()-cpu
            state[kind+'_wall_ns']+=elapsed;state[kind+'_cpu_ns']+=elapsed_cpu
            state[kind+'_calls']+=1
            if kind=='recv':
                state['max_recv_ns']=max(state['max_recv_ns'],elapsed)
                if elapsed>=20_000_000:state['recv_ge20ms']+=1
                if 30_000_000<=elapsed<60_000_000:state['recv_30_60ms']+=1
    def sendall(self,*a,**kw):return self._call('send',self.raw.sendall,*a,**kw)
    def recv(self,*a,**kw):return self._call('recv',self.raw.recv,*a,**kw)

def install():
    import continuation_probe as sink
    from jaclang.data import pgwire
    target=Path(os.environ['TTG_PERF_DIR']);target.mkdir(exist_ok=True)
    generation=os.environ['TTG_PERF_SERVER_GENERATION'];tls=threading.local();lock=threading.Lock();records=[]
    prefix='latency-probe-'+generation+'-'+str(os.getpid())
    enabled=generation=='2'
    old_connect=pgwire.PgWireConnection._connect_socket
    def connect(conn):
        identity=sink._identity(sink.binding())
        redirected=enabled and identity['role']=='background_prefetch'
        before=conn.port
        if redirected:conn.port=int(os.environ['VW_DIAGNOSTIC_BG_PORT'])
        try:result=old_connect(conn)
        finally:conn.port=before
        with (target/(prefix+'.connections.jsonl')).open('a') as f:
            f.write(json.dumps(dict(role=identity['role'],redirected=redirected,connection_id=id(conn),original_port=before,peer_port=conn._sock.getpeername()[1]))+'\n')
        if enabled:conn._sock=SocketProbe(conn._sock,tls)
        return result
    pgwire.PgWireConnection._connect_socket=connect
    def wrap(original,kind):
        def wrapped(conn,*args,**kw):
            if not enabled:return original(conn,*args,**kw)
            previous=getattr(tls,'state',None)
            assert previous is None,'Unexpected nested wire call'
            identity=sink._identity(sink.binding())
            if kind=='single':sql=args[0] if args else kw['sql'];sql_sha=hashlib.sha256(sql.encode()).hexdigest()
            else:sql_sha=None
            state=dict(**identity,kind=kind,sql_sha256=sql_sha,connection_id=id(conn),first_send_ns=None,first_send_cpu_ns=None,
                send_calls=0,recv_calls=0,send_wall_ns=0,recv_wall_ns=0,send_cpu_ns=0,recv_cpu_ns=0,
                send_bytes=0,recv_bytes=0,max_recv_ns=0,recv_ge20ms=0,recv_30_60ms=0)
            state['start_ns']=time.perf_counter_ns();state['start_cpu_ns']=time.thread_time_ns();tls.state=state
            try:return original(conn,*args,**kw)
            except BaseException as exc:state['error_type']=type(exc).__name__;raise
            finally:
                state['end_ns']=time.perf_counter_ns();state['end_cpu_ns']=time.thread_time_ns();tls.state=previous
                state['wall_ns']=state['end_ns']-state['start_ns'];state['cpu_ns']=state['end_cpu_ns']-state['start_cpu_ns']
                if state['first_send_ns'] is not None:
                    state['pre_send_wall_ns']=state['first_send_ns']-state['start_ns'];state['pre_send_cpu_ns']=state['first_send_cpu_ns']-state['start_cpu_ns']
                with lock:records.append(state)
        return wrapped
    pgwire.PgWireConnection.run=wrap(pgwire.PgWireConnection.run,'single')
    pgwire.PgWireConnection.run_batch=wrap(pgwire.PgWireConnection.run_batch,'batch')
    original_flush=sink.flush
    def flush():
        result=original_flush()
        with lock:batch=records[:];records.clear()
        if batch:
            with (target/(prefix+'.jsonl')).open('a') as f:
                for row in batch:f.write(json.dumps(row,separators=(',',':'))+'\n')
        result['latency_probe_records']=len(batch)
        return result
    sink.flush=flush
    (target/(prefix+'.startup.json')).write_text(json.dumps(dict(enabled=enabled,pid=os.getpid(),gil_enabled=sys._is_gil_enabled(),generation=generation,scope='socket wall/current-thread CPU; identical observer on both modes; flush outside HTTP'))+'\n')
    return flush
