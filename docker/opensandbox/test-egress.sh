#!/bin/sh
# Exercise the real pre-start hook in a disposable, networkless PID namespace.
set -eu
image=${1:?Pass the locally built sandbox-egress-image ID}
docker run --rm --pull never --network none -i --entrypoint sh "$image" -s <<'CONTAINER'
set -eu
hook=/opt/opensandbox-egress/cleanup.sh
mkdir /tmp/probe
export PATH=/tmp/probe:$PATH
cat >/tmp/probe/sleep <<'SLEEP'
#!/bin/sh
echo "$1" >>/tmp/waits
exec /bin/sleep "$@"
SLEEP
chmod +x /tmp/probe/sleep

check_wait() {
    : >/tmp/waits
    sh "$hook" >/tmp/hook.log 2>&1
    test "$(cat /tmp/waits)" = "$1"
    grep -q 'stale iptables rules removed' /tmp/hook.log
    grep -q 'stray mitmdump processes reaped' /tmp/hook.log
    grep -q 'cleanup] done' /tmp/hook.log
}

check_wait ""
# A matching process that ignores TERM must still get its grace period and KILL.
ln -s /bin/sleep /tmp/mitmdump
setpriv --reuid=mitmproxy --regid=mitmproxy --clear-groups \
    sh -c 'trap "" TERM; exec /tmp/mitmdump 20' &
child=$!
for attempt in 1 2 3 4 5; do
    /bin/sleep 0.1
    pgrep -u mitmproxy -f mitmdump | grep -qx "$child" && break
done
pgrep -u mitmproxy -f mitmdump | grep -qx "$child"
check_wait 1
rc=0
wait "$child" || rc=$?
test "$rc" = 137

for rc in 2 127; do
    printf '#!/bin/sh\nexit %s\n' "$rc" >/tmp/probe/pgrep
    chmod +x /tmp/probe/pgrep
    check_wait 1
done
echo "PASS fresh start, surviving proxy, lookup error and unavailable pgrep"
CONTAINER
