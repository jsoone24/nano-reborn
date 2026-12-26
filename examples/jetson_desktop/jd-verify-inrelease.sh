#!/bin/sh
# SPDX-License-Identifier: MIT
# Nano Reborn: verify a repository InRelease against one pinned signing key.
#   sh jd-verify-inrelease.sh KEYRING INRELEASE FINGERPRINT     (exit 0 = accepted)
# Accepted when gpgv reports a VALIDSIG by exactly FINGERPRINT (signing key or its primary key) from KEYRING and
# no bad, expired or revoked signature.  A further signature by a key that is NOT in the keyring (ERRSIG/NO_PUBKEY)
# is tolerated, as apt does: Launchpad PPAs sign their InRelease twice during key rotation (the Mozilla Team PPA:
# current RSA-4096 738BEB93... and legacy RSA-1024 0AB21567...), and plain gpgv then exits 2 although the pinned
# key's signature is good.  Plain "gpgv && ..." is therefore the wrong test.
set -u
[ $# -eq 3 ] || { echo "usage: $0 KEYRING INRELEASE FINGERPRINT" >&2; exit 2; }
st=$(gpgv --status-fd 1 --keyring "$1" "$2" 2>/dev/null)
if printf '%s\n' "$st" | grep -Eq '^\[GNUPG:\] (BADSIG|EXPSIG|EXPKEYSIG|REVKEYSIG) '; then
	echo "REJECT bad/expired/revoked signature in $2" >&2; exit 1
fi
if printf '%s\n' "$st" | awk -v f="$3" '$2 == "VALIDSIG" && ($3 == f || $NF == f) {ok = 1} END {exit !ok}'; then
	others=$(printf '%s\n' "$st" | awk '$2 == "ERRSIG" {print $NF}' | tr '\n' ' ')
	echo "ACCEPT $2 validsig=$3${others:+ unverifiable_other_signatures=$others}"
	exit 0
fi
echo "REJECT no valid signature by $3 in $2" >&2
exit 1
