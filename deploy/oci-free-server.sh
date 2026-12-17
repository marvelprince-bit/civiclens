#!/usr/bin/env bash
# Get CivicLens a free Oracle Cloud Arm server, retrying until Oracle has capacity.
# Run it in Oracle Cloud Shell (the >_ icon at the top of the Oracle console):
#
#     curl -fsSLO https://raw.githubusercontent.com/marvelprince-bit/civiclens/main/deploy/oci-free-server.sh && bash oci-free-server.sh
#
# Safe to run again at any time: it reuses the network, the key and any server it already made.
# It tries 4 cores / 24 GB first, then 2 cores / 12 GB, then waits and tries again.
# Everything stays inside the Always Free allowance (Arm A1 up to 4 cores and 24 GB, 150 GB of the 200 GB free disk).
set -uo pipefail

T="${OCI_TENANCY:?Run this in Oracle Cloud Shell}"
NAME=civiclens
KEY="$HOME/.ssh/civiclens"
WAIT="${WAIT:-180}"
say() { printf '%s  %s\n' "$(date -u +%H:%M:%S)" "$*"; }

# 1. A server already made? Then just print its address.
existing=$(oci compute instance list -c "$T" --display-name "$NAME" --all \
  --query 'data[?"lifecycle-state"!=`TERMINATED` && "lifecycle-state"!=`TERMINATING`] | [0].id' --raw-output 2>/dev/null)
if [ -n "$existing" ] && [ "$existing" != "null" ]; then
  ip=$(oci compute instance list-vnics --instance-id "$existing" --query 'data[0]."public-ip"' --raw-output)
  say "The server already exists. Address: $ip"
  say "Connect with:  ssh -i $KEY ubuntu@$ip"
  exit 0
fi

# 2. SSH key, kept in Cloud Shell's home folder (it stays there between sessions).
if [ ! -f "$KEY" ] || [ ! -f "$KEY.pub" ]; then
  mkdir -p "$HOME/.ssh"; rm -f "$KEY" "$KEY.pub"
  ssh-keygen -t rsa -b 4096 -N "" -f "$KEY" -C civiclens >/dev/null 2>&1   # Cloud Shell runs in FIPS mode: no ed25519
  [ -f "$KEY.pub" ] || { say "Could not make an SSH key"; exit 1; }
  say "Made a new SSH key in $KEY"
fi

# 3. Network: reuse a public subnet if one exists, otherwise build one.
SUBNET=$(oci network subnet list -c "$T" --all \
  --query 'data[?"prohibit-public-ip-on-vnic"==`false` && "lifecycle-state"==`AVAILABLE`] | [0].id' --raw-output 2>/dev/null)
if [ -z "$SUBNET" ] || [ "$SUBNET" = "null" ]; then
  say "Building the network (one time)"
  VCN=$(oci network vcn create -c "$T" --cidr-blocks '["10.0.0.0/16"]' --display-name civiclens-vcn --dns-label civiclens \
    --wait-for-state AVAILABLE --query 'data.id' --raw-output) || { say "Could not create the network"; exit 1; }
  IGW=$(oci network internet-gateway create -c "$T" --vcn-id "$VCN" --is-enabled true --display-name civiclens-igw \
    --wait-for-state AVAILABLE --query 'data.id' --raw-output)
  RT=$(oci network vcn get --vcn-id "$VCN" --query 'data."default-route-table-id"' --raw-output)
  oci network route-table update --rt-id "$RT" --force \
    --route-rules "[{\"destination\":\"0.0.0.0/0\",\"destinationType\":\"CIDR_BLOCK\",\"networkEntityId\":\"$IGW\"}]" >/dev/null
  SUBNET=$(oci network subnet create -c "$T" --vcn-id "$VCN" --cidr-block 10.0.0.0/24 --display-name civiclens-subnet --dns-label pub \
    --wait-for-state AVAILABLE --query 'data.id' --raw-output)
fi
VCN=$(oci network subnet get --subnet-id "$SUBNET" --query 'data."vcn-id"' --raw-output)
SL=$(oci network subnet get --subnet-id "$SUBNET" --query 'data."security-list-ids"[0]' --raw-output)
CIDR=$(oci network vcn get --vcn-id "$VCN" --query 'data."cidr-blocks"[0]' --raw-output)

# 4. Open web ports 80 and 443 (SSH 22 is open by default). Keeps Oracle's default rules.
if ! oci network security-list get --security-list-id "$SL" --query 'data."ingress-security-rules"[]."tcp-options"."destination-port-range".min' 2>/dev/null | grep -qw 443; then
  rules=$(cat <<EOF
[{"source":"0.0.0.0/0","protocol":"6","isStateless":false,"tcpOptions":{"destinationPortRange":{"min":22,"max":22}}},
 {"source":"0.0.0.0/0","protocol":"6","isStateless":false,"tcpOptions":{"destinationPortRange":{"min":80,"max":80}}},
 {"source":"0.0.0.0/0","protocol":"6","isStateless":false,"tcpOptions":{"destinationPortRange":{"min":443,"max":443}}},
 {"source":"0.0.0.0/0","protocol":"1","isStateless":false,"icmpOptions":{"type":3,"code":4}},
 {"source":"$CIDR","protocol":"1","isStateless":false,"icmpOptions":{"type":3}}]
EOF
)
  oci network security-list update --security-list-id "$SL" --ingress-security-rules "$rules" --force >/dev/null \
    && say "Opened ports 80 and 443" || say "Could not open ports 80 and 443; add them by hand in the security list"
fi

# 5. The Ubuntu 24.04 image for Arm, and the availability domain.
IMG=$(oci compute image list -c "$T" --operating-system "Canonical Ubuntu" --operating-system-version "24.04" \
  --shape VM.Standard.A1.Flex --sort-by TIMECREATED --sort-order DESC --query 'data[?!contains("display-name",`Minimal`)] | [0].id' --raw-output)
AD=$(oci iam availability-domain list -c "$T" --query 'data[0].name' --raw-output)
[ -n "$IMG" ] && [ "$IMG" != "null" ] || { say "No Ubuntu 24.04 Arm image found"; exit 1; }

# 6. Try until Oracle has room.
n=0
while true; do
  for cfg in "4 24" "2 12"; do
    set -- $cfg; n=$((n+1))
    out=$(oci compute instance launch -c "$T" --availability-domain "$AD" --display-name "$NAME" \
      --shape VM.Standard.A1.Flex --shape-config "{\"ocpus\":$1,\"memoryInGBs\":$2}" \
      --image-id "$IMG" --subnet-id "$SUBNET" --assign-public-ip true \
      --boot-volume-size-in-gbs 150 --ssh-authorized-keys-file "$KEY.pub" \
      --wait-for-state RUNNING --query 'data.id' --raw-output 2>&1)
    id=$(grep -o 'ocid1\.instance[^"[:space:]]*' <<<"$out" | head -1)
    if [ -n "$id" ]; then
      ip=$(oci compute instance list-vnics --instance-id "$id" --query 'data[0]."public-ip"' --raw-output)
      say "DONE on attempt $n: $1 cores, $2 GB. Address: $ip"
      say "Connect with:  ssh -i $KEY ubuntu@$ip"
      [ "$1" = 2 ] && say "Later, when Oracle has room, stop the server and raise it to 4 cores / 24 GB (Edit shape)."
      exit 0
    elif grep -qi "capacity" <<<"$out"; then
      say "Attempt $n ($1 cores): Oracle is out of capacity"
    elif grep -qi "TooManyRequests\|429" <<<"$out"; then
      say "Attempt $n: Oracle asked us to slow down"; sleep 300
    else
      say "Attempt $n failed with an unexpected error:"; printf '%s\n' "$out" | tail -5; exit 1
    fi
  done
  say "Waiting $WAIT seconds before trying again (Ctrl+C to stop; run the script again any time)"
  sleep "$WAIT"
done
