#!/bin/sh
# Copyright (c) 2026 Real Time Enterprises, Inc.
# Talks straight to each site's nginx container. Run by tests/functional.py
# inside a curl container on the test network; ATLAS, ARCHIVE, REDIRECT and
# LEGACY are the container host names.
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
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
lower() { tr '[:upper:]' '[:lower:]'; }

echo "== static site with robots.txt, expires and X-Robots-Tag"
check "/ is 200" "200" "$(code "http://$ATLAS:8080/")"
check "serves its content" "atlas home" "$(curl -s "http://$ATLAS:8080/")"
H=$(curl -sI "http://$ATLAS:8080/" | lower)
check "X-Robots-Tag header" "x-robots-tag: noindex, nofollow" "$H"
check "expires 7d" "max-age=604800" "$H"
case "$H" in
*"nginx/"*)
	fail=$((fail + 1))
	echo "FAIL server_tokens leaks a version"
	;;
*)
	pass=$((pass + 1))
	echo "PASS server_tokens off"
	;;
esac
check "robots.txt keeps the \$" 'Disallow: /*.pdf$' "$(curl -s "http://$ATLAS:8080/robots.txt")"
check "robots.txt is text/plain" "text/plain" "$(curl -sI "http://$ATLAS:8080/robots.txt" | lower)"
check "missing file is 404" "404" "$(code "http://$ATLAS:8080/nope.png")"
check "no directory listing by default" "403" "$(code "http://$ATLAS:8080/tiles/")"
check "/healthz refused from the network" "403" "$(code "http://$ATLAS:8080/healthz")"
check "/healthz not spoofable by header" "403" "$(code -H 'X-Forwarded-For: 127.0.0.1' "http://$ATLAS:8080/healthz")"

echo "== archive: autoindex, relative symlink, no X-Robots-Tag"
check "listing is shown" "thread1" "$(curl -s "http://$ARCHIVE:8080/lists/")"
check "relative symlink works" "thread one" "$(curl -s "http://$ARCHIVE:8080/lists/thread1/")"
H=$(curl -sI "http://$ARCHIVE:8080/" | lower)
check "expires 30d" "max-age=2592000" "$H"
case "$H" in
*x-robots-tag*)
	fail=$((fail + 1))
	echo "FAIL archive should send no X-Robots-Tag"
	;;
*)
	pass=$((pass + 1))
	echo "PASS archive sends no X-Robots-Tag"
	;;
esac

echo "== redirects"
check "keeps path and query" "location: https://archive.example.org/some/path?x=1" "$(curl -sI "http://$REDIRECT:8080/some/path?x=1" | lower)"
check "status 301" "301" "$(code "http://$REDIRECT:8080/a")"
check "redirect of /" "location: https://archive.example.org/" "$(curl -sI "http://$REDIRECT:8080/" | lower)"
check "302 without path" "302 https://new.example.org" "$(code "http://$LEGACY:8080/a/b") $(curl -sI "http://$LEGACY:8080/a/b" | grep -i '^location' | tr -d '\r' | sed 's/^[Ll]ocation: //')"

echo "== nginx limits are keyed on the real client IP"
n429=0
i=0
while [ "$i" -lt 45 ]; do
	c=$(code -H 'X-Forwarded-For: 203.0.113.9' "http://$ATLAS:8080/")
	[ "$c" = 429 ] && n429=$((n429 + 1))
	i=$((i + 1))
done
if [ "$n429" -ge 10 ]; then
	pass=$((pass + 1))
	echo "PASS hammering client throttled ($n429 x 429 of 45)"
else
	fail=$((fail + 1))
	echo "FAIL expected many 429s, got $n429"
fi
check "a different real client is not throttled" "200" "$(code -H 'X-Forwarded-For: 203.0.113.77' "http://$ATLAS:8080/")"
check "the connecting address is not throttled" "200" "$(code "http://$ATLAS:8080/")"

echo "== bandwidth: limit_rate 1m after 10m"
secs=$(curl -s -o /dev/null -w '%{time_total}' "http://$ATLAS:8080/big.bin")
if [ "$(echo "$secs" | cut -d. -f1)" -ge 1 ]; then
	pass=$((pass + 1))
	echo "PASS 12 MB download throttled (${secs}s)"
else
	fail=$((fail + 1))
	echo "FAIL 12 MB download took only ${secs}s"
fi

echo
echo "client tests: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
