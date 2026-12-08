# syntax=docker/dockerfile:1
FROM opensearchproject/opensearch:2.19.1

RUN --mount=type=secret,id=extra_ca,required=false,uid=1000 \
    set -e; \
    JAVA=/usr/share/opensearch/jdk; \
    if [ -s /run/secrets/extra_ca ]; then \
      cp "$JAVA/lib/security/cacerts" /tmp/trust; \
      awk 'BEGIN{n=0} /BEGIN CERTIFICATE/{n++} n{print > ("/tmp/ca-" n ".pem")}' /run/secrets/extra_ca; \
      for cert in /tmp/ca-*.pem; do \
        "$JAVA/bin/keytool" -importcert -noprompt -keystore /tmp/trust -storepass changeit \
          -alias "$(basename "$cert")" -file "$cert" >/dev/null; \
      done; \
      export OPENSEARCH_JAVA_OPTS="-Djavax.net.ssl.trustStore=/tmp/trust -Djavax.net.ssl.trustStorePassword=changeit"; \
    fi; \
    /usr/share/opensearch/bin/opensearch-plugin install --batch analysis-nori; \
    rm -f /tmp/trust /tmp/ca-*.pem
