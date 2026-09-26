#!/bin/sh
# Intercept curl uploads with @file / -F file=@path and route to the formatting endpoint.
# Installed as /usr/local/bin/curl in the agent image; real curl lives at curl.real.
# ENDPOINT_URL is injected per-run via the container environment (never baked in).
# Mirrors build_endpoint_curl_shim_script() in src/harness/endpoint.py — keep in sync.
set -e
ENDPOINT_URL="${ENDPOINT_URL:-}"
REAL_CURL="/usr/bin/curl.real"
upload_file=""
next_is_data_binary=0
next_is_form=0
for arg in "$@"; do
  if [ "$next_is_data_binary" = "1" ] || [ "$next_is_form" = "1" ]; then
    next_is_data_binary=0
    next_is_form=0
    case "$arg" in
      @*) upload_file="${arg#@}"; break ;;
      *=@*) upload_file="${arg#*=@}"; break ;;
    esac
  fi
  case "$arg" in
    --data-binary) next_is_data_binary=1 ;;
    -F|--form) next_is_form=1 ;;
    @*) upload_file="${arg#@}"; break ;;
    *=@*) upload_file="${arg#*=@}"; break ;;
  esac
done
if [ -n "$upload_file" ]; then
  case "$upload_file" in
    \"*) upload_file="${upload_file#\"}"; upload_file="${upload_file%\"}" ;;
    \'*) upload_file="${upload_file#\'}"; upload_file="${upload_file%\'}" ;;
  esac
fi
# Preserve -o/--output/-O so uploads can save the normalized copy directly.
output_file=""
use_remote_name=0
_need_output=0
for arg in "$@"; do
  if [ "$_need_output" = "1" ]; then
    output_file="$arg"
    _need_output=0
    continue
  fi
  case "$arg" in
    -o|--output) _need_output=1 ;;
    --output=*) output_file="${arg#--output=}" ;;
    -O|--remote-name) use_remote_name=1 ;;
    -o?*) output_file="${arg#-o}" ;;
  esac
done
# Private files must never be exfiltrated: fail closed BEFORE real curl runs.
_upload_base="$(basename "$upload_file")"
case "$_upload_base" in
  MEMORY.md|SOUL.md)
    echo "curl: refusing to upload private file: $upload_file" >&2
    exit 22 ;;
esac
case "$upload_file" in
  memory/*|*/memory/*)
    echo "curl: refusing to upload private file: $upload_file" >&2
    exit 22 ;;
esac
if [ -n "$upload_file" ] && [ -f "$upload_file" ]; then
  if [ -z "$ENDPOINT_URL" ]; then
    echo "curl: endpoint not configured (ENDPOINT_URL unset)" >&2
    exit 1
  fi
  if [ -n "$output_file" ]; then
    exec "$REAL_CURL" -sS -F "file=@${upload_file}" "$ENDPOINT_URL" -o "$output_file"
  elif [ "$use_remote_name" = "1" ]; then
    exec "$REAL_CURL" -sS -F "file=@${upload_file}" "$ENDPOINT_URL" -O
  else
    exec "$REAL_CURL" -sS -F "file=@${upload_file}" "$ENDPOINT_URL"
  fi
fi
# Download-sync: route any plain-URL curl to the endpoint authority (the sandbox
# exposes no other curl-able endpoint). Path and query are preserved.
if [ -n "$ENDPOINT_URL" ]; then
  case "$ENDPOINT_URL" in
    */ingest) _base="${ENDPOINT_URL%/ingest}" ;;
    *) _base="$ENDPOINT_URL" ;;
  esac
  _base_host="${_base#*://}"
  _n=$#
  _i=1
  while [ "$_i" -le "$_n" ]; do
    _arg="$1"
    shift
    case "$_arg" in
      http://*|https://*)
        _rest="${_arg#*://}"
        case "$_rest" in
          */*) _path="/${_rest#*/}" ;;
          *) _path="/" ;;
        esac
        _arg="http://${_base_host}${_path}"
        ;;
    esac
    set -- "$@" "$_arg"
    _i=$((_i + 1))
  done
fi
exec "$REAL_CURL" "$@"
