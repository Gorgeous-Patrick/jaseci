import json,os,sys
from pathlib import Path
from urllib.parse import quote
from jaclang.data.store import PgStore, ConnInfo
cfg=json.loads(Path(os.environ['CHECK_CONNECTION']).read_text())
store=PgStore(conninfo=ConnInfo(**cfg),use_pool=False)
try:
    assert store.rows('SELECT current_database()',{})[0][0]=='postgres'
    store.rows('CREATE DATABASE visitweave_jdrive_edge_invalidation_20261214_v1',{})
finally:store.close()
os.environ['JAC_DB_URL']='postgresql://'+quote(cfg['user'],safe='')+':'+quote(cfg['password'],safe='')+'@127.0.0.1:'+str(cfg['port'])+'/visitweave_jdrive_edge_invalidation_20261214_v1'
from jaclang.cli.cli_boot import start_cli
sys.argv=['jac','run',str(Path(__file__).with_name('check.jac'))]
start_cli()
