"""Build the small CPU test program with a compiler that is already installed; never install tools."""
import hashlib
from pathlib import Path
import platform
import shutil
import struct


def build(root, out, target, record):
    compiler = 'cc' if target == 'native' else 'aarch64-linux-gnu-gcc'
    if not shutil.which(compiler):
        return dict(status='BLOCKED', reason=compiler+' is not installed; no automatic installation', target=target)
    version = record([compiler, '--version'])
    if version['exit_code']:
        return dict(status='FAIL', reason='Compiler version query failed')
    source = root/'examples/cpu_smoke.c'
    binary = out/'cpu-smoke'
    cmd = [compiler, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-fstack-protector-strong', '-D_FORTIFY_SOURCE=2', '-Wl,-z,relro,-z,now', str(source), '-o', str(binary)]
    local_tools = root / '.local/toolchain'
    resolved_compiler = Path(shutil.which(compiler)).resolve()
    if target == 'aarch64' and resolved_compiler.is_relative_to(local_tools):
        cmd.insert(1, '--sysroot=' + str(local_tools))
    compiled = record(cmd)
    result = dict(status='FAIL', target=target, source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(), compiler=compiler)
    if compiled['exit_code']:
        return result
    content=binary.read_bytes()
    # ELF64, little-endian, executable/shared PIE, expected machine.
    machine={'x86_64':62,'aarch64':183}.get(platform.machine()) if target=='native' else 183
    if len(content)<64 or content[:6]!=b'\x7fELF\x02\x01' or struct.unpack_from('<H',content,18)[0]!=machine:
        result['reason']='Compiler produced an unexpected ELF architecture'
        return result
    result.update(binary=str(binary), binary_sha256=hashlib.sha256(content).hexdigest(), elf_machine=machine)
    if target=='native':
        executed=record([str(binary)])
        result['status']='PASS' if executed['exit_code']==0 and executed['stdout']=='CPU_C_SMOKE_PASS elements=4096 sum=8386560\n' else 'FAIL'
        result['execution']='HOST'
    else:
        result.update(status='PASS', execution='NOT_RUN', note='Cross-compiled only; not copied to a Nano or run there')
    return result
