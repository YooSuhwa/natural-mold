FROM opensandbox/egress:v1.1.7

# Keep the upstream supervisor and both signals. A fresh PID namespace has
# nothing to reap. Only pgrep's explicit "no match" (1) can skip the grace
# period. If the process is still present or the check fails, wait as before.
RUN set -eu; \
    hook=/opt/opensandbox-egress/cleanup.sh; \
    test "$(grep -c '^  sleep 1$' "$hook")" = 1; \
    grep -q '^  try pkill -TERM -u mitmproxy -f mitmdump$' "$hook"; \
    grep -q '^  try pkill -KILL -u mitmproxy -f mitmdump$' "$hook"; \
    sed -i 's/^  sleep 1$/  if pgrep -u mitmproxy -f mitmdump >\/dev\/null 2>\&1 || [ "$?" != 1 ]; then sleep 1; fi/' "$hook"; \
    sh -n "$hook"
