# Shared settings for requests passed to the API.
proxy_http_version 1.1;
proxy_set_header Connection "";
proxy_set_header Host $host;
# This proxy is the first hop, so the client address is SET, not appended: a caller cannot supply its
# own X-Forwarded-For. The API trusts exactly one hop (SOC_TRUSTED_PROXY_HOPS=1).
proxy_set_header X-Forwarded-For $remote_addr;
proxy_set_header X-Forwarded-Proto https;
proxy_connect_timeout 5s;
proxy_send_timeout 30s;
# JSON responses keep the API's own, stricter headers (Content-Security-Policy "default-src 'none'",
# no-store, nosniff, DENY, HSTS). Declaring a header here stops nginx from also adding the interface's
# page-level set from the server block, so each header is sent exactly once.
add_header X-Robots-Tag "noindex, nofollow" always;
