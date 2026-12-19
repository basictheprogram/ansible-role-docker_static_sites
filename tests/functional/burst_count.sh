#!/bin/sh
# Copyright (c) 2026 Real Time Enterprises, Inc.
# Send 30 quick requests straight to one nginx as one real client (via
# X-Forwarded-For) and print how many were refused: "429 <count>".
n=0
i=0
while [ "$i" -lt 30 ]; do
	c=$(curl -s -o /dev/null -w '%{http_code}' -H 'X-Forwarded-For: 198.51.100.5' "http://$ATLAS:8080/")
	[ "$c" = 429 ] && n=$((n + 1))
	i=$((i + 1))
done
echo "429 $n"
