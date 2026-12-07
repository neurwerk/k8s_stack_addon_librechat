{{/* Keep this validator identical in app/shared: each chart is independently packaged. */}}
{{- define "librechat.speechEndpoints" -}}
{{- $endpoints := dict -}}
{{- range $direction := list "stt" "tts" -}}
  {{- $settings := index $.Values.frontendLibrechat.speech $direction -}}
  {{- $field := printf "frontendLibrechat.speech.%s" $direction -}}
  {{- if not (and (kindIs "bool" $settings.enabled) (kindIs "bool" $settings.auth.enabled)) -}}
    {{- fail (printf "%s enabled and auth.enabled must be booleans" $field) -}}
  {{- end -}}
  {{- if and (eq $direction "tts") (not (kindIs "bool" $settings.allowExternal)) -}}
    {{- fail (printf "%s.allowExternal must be a boolean" $field) -}}
  {{- end -}}
  {{- if $settings.enabled -}}
    {{- if ne $settings.provider "openai-compatible" -}}
      {{- fail (printf "%s.provider must be openai-compatible" $field) -}}
    {{- end -}}
    {{- if not (and (kindIs "string" $settings.model) (not (empty (trim $settings.model))) (not (contains "${" $settings.model))) -}}
      {{- fail (printf "%s.model must be a nonempty literal string without environment substitutions" $field) -}}
    {{- end -}}
    {{- if eq $direction "tts" -}}
      {{- if not (and (kindIs "slice" $settings.voices) (not (empty $settings.voices))) -}}
        {{- fail (printf "%s.voices must be a nonempty list" $field) -}}
      {{- end -}}
      {{- range $settings.voices -}}
        {{- if not (and (kindIs "string" .) (not (empty (trim .))) (not (contains "${" .)) (ne (upper (trim .)) "ALL")) -}}
          {{- fail (printf "%s.voices entries must be nonempty literal names without environment substitutions; ALL is reserved (case-insensitive)" $field) -}}
        {{- end -}}
      {{- end -}}
    {{- end -}}
    {{- $url := $settings.url -}}
    {{- $octet := "(0|[1-9][0-9]?|1[0-9]{2}|2[0-4][0-9]|25[0-5])" -}}
    {{- $ipv4 := printf "%s\\.%s\\.%s\\.%s" $octet $octet $octet $octet -}}
    {{- $local := regexMatch (printf "^https?://%s:[1-9][0-9]{0,4}/[A-Za-z0-9._~/-]+$" $ipv4) $url -}}
    {{- $httpsHost := `https://([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}(:443)?` -}}
    {{- $external := and (eq $direction "tts") $settings.allowExternal (regexMatch (printf "^%s/[A-Za-z0-9._~/-]+$" $httpsHost) $url) -}}
    {{- $gateway := default dict $settings.gateway -}}
    {{- $gatewayConfigured := $gateway.enabled -}}
    {{- if not (or $local $external $gatewayConfigured) -}}
      {{- fail (printf "%s.url must be a literal RFC1918 HTTP(S) URL with explicit port and full API path, or an approved DNS HTTPS:443 endpoint" $field) -}}
    {{- end -}}
    {{- $egressIPv4 := "" -}}
    {{- $credential := dict -}}
    {{- if $gatewayConfigured -}}
      {{- $operation := ternary "audio/transcriptions" "audio/speech" (eq $direction "stt") -}}
      {{- $model := ternary "self-hosted/stt-general" "self-hosted/tts-german" (eq $direction "stt") -}}
      {{- if not (and (eq $url $gateway.allowedUrl) (regexMatch (printf "^%s/([A-Za-z0-9_-]+/)*%s$" $httpsHost $operation) $url)) -}}
        {{- fail (printf "%s.url must exactly match gateway.allowedUrl and be a DNS HTTPS:443 %s endpoint" $field $operation) -}}
      {{- end -}}
      {{- if not (regexMatch (printf "^%s$" $ipv4) (default "" $gateway.egressIPv4)) -}}
        {{- fail (printf "%s.gateway.egressIPv4 must be the gateway's exact IPv4 address" $field) -}}
      {{- end -}}
      {{- if or $settings.auth.enabled (ne $settings.model $model) -}}
        {{- fail (printf "%s gateway requires model %s and auth.enabled=false (direct provider auth)" $field $model) -}}
      {{- end -}}
      {{- $egressIPv4 = $gateway.egressIPv4 -}}
      {{- $credential = dict "secret" (printf "frontend-librechat-%s-gateway-key" $direction) "key" "apiKey" "env" (printf "LIBRECHAT_%s_GATEWAY_API_KEY" (upper $direction)) -}}
    {{- else if $settings.auth.enabled -}}
      {{- $credential = dict "secret" (printf "frontend-librechat-%s-secret" $direction) "key" (printf "%sApiKey" $direction) "env" (printf "LIBRECHAT_%s_API_KEY" (upper $direction)) -}}
    {{- end -}}
    {{- $parsed := urlParse $url -}}
    {{- $parts := splitList ":" $parsed.host -}}
    {{- $host := first $parts -}}
    {{- $port := 443 -}}
    {{- if $local -}}
      {{- $port = int (last $parts) -}}
      {{- if or (gt $port 65535) (not (regexMatch "^(10\\.|172\\.(1[6-9]|2[0-9]|3[01])\\.|192\\.168\\.)" $host)) -}}
        {{- fail (printf "%s.url requires RFC1918 IPv4 and port 1-65535" $field) -}}
      {{- end -}}
      {{- $egressIPv4 = $host -}}
    {{- end -}}
    {{- $_ := set $endpoints $direction (dict "host" $host "port" $port "egressIPv4" $egressIPv4 "settings" $settings "credential" $credential) -}}
  {{- end -}}
{{- end -}}
{{- toYaml $endpoints -}}
{{- end -}}
