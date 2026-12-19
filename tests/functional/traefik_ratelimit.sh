#!/bin/sh
# Copyright (c) 2026 Real Time Enterprises, Inc.
# Hammer one site through Traefik and print how many requests got 429.
# tests/functional.py runs it from two containers (two client IPs).
n=0
i=0
while [ "$i" -lt 40 ]; do
	c=$(curl -sk --connect-to "www.atlas.example.net:443:$TRAEFIK:443" -o /dev/null -w '%{http_code}' https://www.atlas.example.net/)
	[ "$c" = 429 ] && n=$((n + 1))
	i=$((i + 1))
done
echo "429 $n"
