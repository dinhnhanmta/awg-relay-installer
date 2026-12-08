"""Real input-guard tests in temporary namespaces; production host is unchanged."""
import json,os,subprocess,sys,time,uuid
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import panel_access as panel

prefix='panrepo-'+uuid.uuid4().hex[:6];nr=prefix+'r';nc=prefix+'c';created=[];servers=[]
guard='''table inet amnezia_legacy_relay {
 chain input_guard {
  type filter hook input priority -10; policy accept;
  iifname "xui-awg1" counter drop
 }
}
'''
def run(*a,data=None,check=True):
    p=subprocess.run(a,input=data,text=True,capture_output=True,timeout=10)
    if check and p.returncode:raise RuntimeError(' '.join(a[:5])+': '+p.stderr[-300:])
    return p
def ns(name,*a,**kw):return run('ip','netns','exec',name,*a,**kw)
def request(port):return ns(nc,'curl','--noproxy','*','-sS','--connect-timeout','1','--max-time','2','-o','/dev/null','-w','%{http_code}',f'http://8.8.8.8:{port}/',check=False)
before=run('ip','-4','rule').stdout,run('ip','-4','route','show','table','all').stdout,run('nft','-s','list','ruleset').stdout
try:
    for name in (nr,nc):run('ip','netns','add',name);created.append(name);ns(name,'ip','link','set','lo','up')
    ns(nr,'ip','link','add','xui-awg1','type','veth','peer','name','client0')
    ns(nr,'ip','link','set','client0','netns',nc)
    for name,dev,addr in [(nr,'xui-awg1','10.8.0.1/24'),(nc,'client0','10.8.0.250/24')]:
        ns(name,'ip','addr','add',addr,'dev',dev);ns(name,'ip','link','set',dev,'up')
    ns(nc,'ip','route','add','default','via','10.8.0.1')
    for target in ['8.8.8.8','192.168.0.2']:
        ns(nr,'ip','addr','add',target+'/32','dev','lo')
        for port in (2444,22,2096):
            code="from http.server import BaseHTTPRequestHandler,HTTPServer\nclass H(BaseHTTPRequestHandler):\n def do_GET(self): self.send_response(200);self.end_headers();self.wfile.write(b'ok')\n def log_message(self,*a): pass\nHTTPServer(("+repr(target)+','+str(port)+'),H).serve_forever()'
            servers.append(subprocess.Popen(['ip','netns','exec',nr,'python3','-c',code],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL))
    time.sleep(.4);ns(nr,'nft','-f','-',data=guard)
    assert request(2444).returncode!=0
    cases=[]
    for local in ['8.8.8.8','192.168.0.2']:
        rendered=panel.render_guard(guard,'8.8.8.8',local)
        batch='delete table inet amnezia_legacy_relay\n'+rendered
        ns(nr,'nft','-c','-f','-',data=batch);ns(nr,'nft','-f','-',data=batch)
        response=request(2444);assert response.returncode==0 and response.stdout=='200'
        assert request(22).returncode!=0 and request(2096).returncode!=0
        # Exercise the live chain replacement grammar used by the installer.
        ns(nr,'nft','-f','-',data='flush chain inet amnezia_legacy_relay '+panel.CHAIN+'\ndelete chain inet amnezia_legacy_relay '+panel.CHAIN+'\nadd table inet amnezia_legacy_relay {\n'+panel.nat_chain('8.8.8.8',local)+'}\n')
        assert request(2444).stdout=='200'
        cases.append({'target':local,'public_panel_http':200,'ssh_and_subscription_blocked':True})
    print(json.dumps({'panel_input_tests':cases,'original_guard_blocked_panel':True}),flush=True)
finally:
    for p in servers:
        p.terminate()
        try:p.wait(timeout=3)
        except subprocess.TimeoutExpired:p.kill();p.wait()
    for name in reversed(created):run('ip','netns','del',name,check=False)
    after=run('ip','-4','rule').stdout,run('ip','-4','route','show','table','all').stdout,run('nft','-s','list','ruleset').stdout
    assert before==after,'Host networking changed during isolated test'
