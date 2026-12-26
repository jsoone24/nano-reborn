#!/bin/sh
set -eu
result=$(awk 'BEGIN {s=0; for(i=1;i<=100;i++) s+=i; print s}')
[ "$result" = 5050 ]
printf 'CPU_SMOKE_PASS sum=%s\n' "$result"
uname -m
