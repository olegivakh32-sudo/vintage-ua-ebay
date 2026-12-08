#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# != 2 ]]; then
    printf 'Usage: bash %s GRANT_DIRECTORY EXISTING_P103_KEY\n' "$0" >&2
    exit 2
fi
directory=$1
key=$2
lots=(LOT-001 LOT-002 LOT-003)
[[ -r "$key" ]]
for lot in "${lots[@]}"; do
    [[ -s "$directory/$lot.grant.json" && ! -e "$directory/$lot.grant.json.sig" ]]
done

scratch=$(mktemp -d)
trap 'unset pass; rm -f -- "$scratch/public.pem" "$scratch"/LOT-00{1,2,3}.grant.json.sig; rmdir -- "$scratch"' EXIT
IFS= read -r -s -p 'Пароль чинного ключа P103: ' pass </dev/tty
printf '\n' >&2
openssl pkey -in "$key" -passin fd:3 -pubout -out "$scratch/public.pem" 3<<<"$pass"
for lot in "${lots[@]}"; do
    file="$lot.grant.json"
    openssl pkeyutl -sign -rawin -inkey "$key" -passin fd:3 -in "$directory/$file" \
        -out "$scratch/$file.sig" 3<<<"$pass"
    openssl pkeyutl -verify -rawin -pubin -inkey "$scratch/public.pem" -in "$directory/$file" \
        -sigfile "$scratch/$file.sig"
done
unset pass
for lot in "${lots[@]}"; do
    file="$lot.grant.json.sig"
    (set -o noclobber; cat "$scratch/$file" > "$directory/$file")
done
