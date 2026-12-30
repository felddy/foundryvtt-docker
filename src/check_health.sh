#!/bin/bash

# Keep the Docker health check based on curl's success, including in Setup.
"$(/usr/bin/dirname "$0")/request_status.sh" \
  --cookie-jar /tmp/healthcheck-cookiejar.txt \
  --cookie /tmp/healthcheck-cookiejar.txt || exit 1
