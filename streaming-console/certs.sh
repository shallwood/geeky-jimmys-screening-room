#!/bin/sh
set -eu
umask 077
cd /tmp
server=${SERVER_DIR:-/server}
client=${CLIENT_DIR:-/client}
if [ -s "$server/server.key" ] && [ -s "$client/client.key" ] &&
   cmp -s "$server/ca.crt" "$client/ca.crt" &&
   openssl verify -CAfile "$server/ca.crt" "$server/server.crt" "$client/client.crt" >/dev/null &&
   openssl x509 -checkend 2592000 -in "$server/server.crt" -noout >/dev/null &&
   openssl x509 -checkend 2592000 -in "$client/client.crt" -noout >/dev/null; then exit 0; fi
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cd "$work"
cat > ca.cnf <<'CONF'
[req]
distinguished_name=dn
x509_extensions=ext
[dn]
[ext]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always
CONF
openssl req -sha256 -x509 -config ca.cnf -newkey rsa:3072 -nodes -days 730 -subj '/CN=Screening Room Root' -keyout ca.key -out ca.crt
for role in server client; do
  dir=$server; name=screening-stream; purpose=serverAuth
  if [ "$role" = client ]; then dir=$client; name=screening-console; purpose=clientAuth; fi
  printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=%s\nsubjectAltName=DNS:%s\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n' "$purpose" "$name" > leaf.cnf
  openssl req -sha256 -newkey rsa:3072 -nodes -subj "/CN=$name" -keyout "$dir/$role.key" -out leaf.csr
  openssl x509 -sha256 -req -in leaf.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 365 -extfile leaf.cnf -out "$dir/$role.crt"
  cp ca.crt "$dir/"
  if [ "$(id -u)" = 0 ]; then chown 1000:1000 "$dir/"*; fi
done
