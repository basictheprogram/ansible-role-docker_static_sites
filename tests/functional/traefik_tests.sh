#!/bin/sh
# Copyright (c) 2026 Real Time Enterprises, Inc.
# Goes through a real Traefik over TLS. Run by tests/functional.py inside a
# curl container on the test network; TRAEFIK is the Traefik container's host
# name.
pass=0
fail=0
check() { # name, expected substring, actual
	case "$3" in
	*"$2"*)
		pass=$((pass + 1))
		echo "PASS $1"
		;;
	*)
		fail=$((fail + 1))
		echo "FAIL $1"
		echo "     wanted: $2"
		echo "     got:    $3"
		;;
	esac
}
# req HOST PATH [curl args] prints "status|start of body"
req() {
	h=$1
	p=$2
	shift 2
	curl -sk --connect-to "$h:443:$TRAEFIK:443" -o /tmp/b -w '%{http_code}' "$@" "https://$h$p"
	printf '|%s' "$(head -c 60 /tmp/b | tr '\n' ' ')"
}
UA_CLAUDE='Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)'

echo "== routing over TLS"
check "first domain routes to nginx" "200|<html>atlas home" "$(req www.atlas.example.net /)"
check "second domain routes" "200|<html>atlas home" "$(req www.atlas.example.com /)"
check "site without tls_zones routes" "200|<html>archive" "$(req archive.example.org /)"
check "listing passes through" "thread1" "$(curl -sk --connect-to "archive.example.org:443:$TRAEFIK:443" https://archive.example.org/lists/)"
check "unknown host is 404 from Traefik" "404" "$(req nothing.example.com /)"
check "redirect keeps path" "301 https://archive.example.org/a/b?c=1" "$(curl -sk --connect-to "www.play.example.org:443:$TRAEFIK:443" -o /dev/null -w '%{http_code} %{redirect_url}' 'https://www.play.example.org/a/b?c=1')"

echo "== crawler 403 (noop@internal behind an ipAllowList)"
check "GPTBot is 403" "403" "$(req www.atlas.example.net / -A GPTBot)"
check "ClaudeBot inside a longer UA is 403" "403" "$(req www.atlas.example.net / -A "$UA_CLAUDE")"
check "match ignores case" "403" "$(req www.atlas.example.com / -A 'claudebot/2')"
check "applies on the redirect site" "403" "$(req www.play.example.com / -A Bytespider)"
check "applies on a deep path" "403" "$(req www.atlas.example.net /tiles/t1.png -A CCBot)"
check "browser UA is 200" "200|<html>atlas home" "$(req www.atlas.example.net / -A 'Mozilla/5.0 (X11; Linux x86_64) Firefox/130.0')"
check "curl UA is 200" "200|<html>atlas home" "$(req www.atlas.example.net /)"
check "site with an empty list lets GPTBot in" "200|<html>archive" "$(req archive.example.org / -A GPTBot)"

echo
echo "traefik tests: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
