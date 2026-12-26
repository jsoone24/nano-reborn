"""Make the shell script that carries one GPU test program to the board, and check its output."""
import base64,shlex,json,re
PROBES=('cuda','cudnn','pytorch','tensorrt','graphics','video')
def payload(root,name,serial,python='python3'):
    if name not in PROBES:raise ValueError('Unknown probe')
    if python!='python3' and (not re.fullmatch(r'/[A-Za-z0-9_./-]{1,240}',python) or '..' in python.split('/')):
        raise ValueError('Device Python must be python3 or an absolute path without traversal')
    files={'common.py':root/'tests/device/common.py',name+'_probe.py':root/('tests/device/'+name+'_probe.py')}
    if name=='cuda':files['vector_add.ptx']=root/'examples/vector_add.ptx'
    script='set -eu\ncd -- "$(dirname -- "$0")"\ncommand -v '+shlex.quote(python)+' >/dev/null || exit 2\n'
    for filename,path in files.items():
        script+="printf '%s' "+shlex.quote(base64.b64encode(path.read_bytes()).decode())+' | base64 -d > '+shlex.quote(filename)+'\n'
    return script+'exec '+shlex.quote(python)+' '+shlex.quote(name+'_probe.py')+' --serial '+shlex.quote(serial)+'\n'
def passed(stdout,name):
    lines=stdout.splitlines()
    if 'DEVICE_PROBE_PASS '+name not in lines:return False
    reports=[]
    for line in lines:
        try:value=json.loads(line)
        except ValueError:continue
        if isinstance(value,dict) and value.get('probe')==name:reports.append(value)
    return len(reports)==1 and reports[0].get('status')=='PASS' and reports[0].get('evidence_class')=='REAL_NANO' and bool(reports[0].get('measurement'))
