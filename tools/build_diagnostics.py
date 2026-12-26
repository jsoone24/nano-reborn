"""Pick the errors out of the output of a kernel build: failed objects and compiler messages."""
import re


def kbuild_failures(stderr):
    return {
        'failed_objects': sorted(set(re.findall(r': ([^\s\]]+\.o)\] Error \d+', stderr))),
        'diagnostics': [line for line in stderr.splitlines() if 'error:' in line],
    }
