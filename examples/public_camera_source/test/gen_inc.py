"""Write empty bodies for every pure virtual function of an interface class in a header."""
import re, sys
text = open(sys.argv[1]).read()
c = re.search(r'class %s : public Interface\s*\{(.*?)\n\};' % sys.argv[2], text, re.S).group(1)
c = re.sub(r'/\*.*?\*/', '', c, flags=re.S)
c = re.sub(r'//[^\n]*', '', c)
for m in re.finditer(r'virtual\s+(.*?)\s*=\s*0\s*;', c, re.S):
    d = re.sub(r'\s+', ' ', m.group(1))
    head = d[:d.index('(')]
    ret, name = head.rsplit(' ', 1)
    if name.startswith('*'):
        ret, name = ret + '*', name[1:]
    ret = ret.strip()
    named = {'AeAntibandingMode': 'AE_ANTIBANDING_MODE_OFF', 'AeMode': 'AE_MODE_ON', 'AwbMode': 'AWB_MODE_OFF', 'AfMode': 'AF_MODE_OFF'}
    if ret in named:
        print('  %s override { return %s; }' % (d, named[ret]))
        continue
    body = {'Status': 'return STATUS_OK;', 'void': ''}.get(ret, 'static %s v = %s(); return v;' % (ret.replace('const ', '').replace('&', ''), ret.replace('const ', '').replace('&', '')) if '*' not in ret else 'return NULL;')
    print('  %s override { %s }' % (d, body))
