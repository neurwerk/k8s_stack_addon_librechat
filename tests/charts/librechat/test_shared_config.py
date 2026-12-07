"""Rendered configuration contracts for the shared LibreChat chart."""

from __future__ import annotations

import re
import textwrap
import unittest

import yaml

from .helpers import render_chart, resource, resources_of_kind

DISABLE_OPTIONAL_CAPABILITIES = (
    "--set",
    "frontendLibrechat.codeInterpreter.enabled=false",
    "--set",
    "frontendLibrechat.rag.enabled=false",
)


def render_librechat_config(*extra_args: str) -> str:
    """Render the embedded application configuration from its ConfigMap."""
    manifest = render_chart("shared", extra_args=extra_args).stdout
    config_map = resource(manifest, "ConfigMap", "frontend-librechat-config-map")
    marker = "  librechat.yaml: |\n"
    if marker not in config_map:
        raise AssertionError("rendered ConfigMap has no librechat.yaml block")
    return textwrap.dedent(config_map.split(marker, 1)[1])


def agent_capabilities(config: str) -> list[str]:
    """Return the exact rendered agent capability allowlist."""
    match = re.search(
        r"(?m)^  agents:\n    capabilities:(?: \[\])?"
        r"(?P<items>(?:\n      - [^\n]+)*)$",
        config,
    )
    if match is None:
        raise AssertionError("rendered config has no agent capabilities")
    return re.findall(r"(?m)^      - ([^\n]+)$", match.group("items"))


class SharedConfigTests(unittest.TestCase):
    """Keep generated agent, reasoning, and MCP settings aligned."""

    def test_chart_inputs_reject_truthy_strings_and_invalid_workload_numbers(self) -> None:
        cases = (
            ("app", "--set-string", "frontendLibrechat.rag.enabled=false", "rag", True, ()),
            ("shared", "--set-string", "mcp-servers.enabled=false", "mcp-servers", True,
             ("--set", "mcp-servers.catalog.presets.brave.enabled=true")),
            ("shared", "--set-string", "external-api-providers[0].enabled=false",
             "external-api-providers", True, ()),
            ("admin-panel", "--set-string", "frontendLibrechat.adminPanel.serviceMonitor.enabled=false",
             "serviceMonitor", True, ()),
            ("certificate-approval", "--set-string", "frontendLibrechat.enabled=false",
             "enabled", True, ()),
            ("app", "--set-json", "frontendLibrechat.app.replicas=0.5", "replicas", False, ()),
            ("app", "--set", "frontendLibrechat.app.service.port=0", "port", False, ()),
        )
        for chart, flag, value, field, boolean, extra in cases:
            with self.subTest(chart=chart, value=value):
                result = render_chart(chart, extra_args=(*extra, flag, value), check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout.strip(), "")
                self.assertIn(field, result.stderr)
                if boolean:
                    self.assertIn("boolean", result.stderr)

    def test_runtime_keys_are_delivered_directly_without_helm_credentials(self) -> None:
        manifest = render_chart("shared", extra_args=(
            "--set-string", "frontendLibrechatSecrets.credsKey=synthetic-must-not-render",
            "--set-string", "frontendLibrechatSecrets.documentdbPassword=synthetic-must-not-render",
        )).stdout
        self.assertNotIn("synthetic-must-not-render", manifest)
        self.assertEqual(resources_of_kind(manifest, "Secret"), [])
        delivery = yaml.safe_load(resource(manifest, "ExternalSecret", "frontend-librechat-runtime-secret"))["spec"]
        self.assertEqual(delivery["target"]["name"], "frontend-librechat-secret")
        template = delivery["target"]["template"]
        self.assertEqual(template["mergePolicy"], "Replace")
        data = template["data"]
        fields = {
            "CREDS_IV": "credsIv", "CREDS_KEY": "credsKey",
            "JWT_REFRESH_SECRET": "jwtRefreshSecret", "JWT_SECRET": "jwtSecret",
            "MEILI_MASTER_KEY": "meiliMasterKey", "OPENID_CLIENT_SECRET": "openidClientSecret",
            "OPENID_SESSION_SECRET": "openidSessionSecret", "VALKEY_PASSWORD": "valkeyPassword",
        }
        for key, field in fields.items():
            self.assertEqual(data[key], "{{ ." + field + " }}")
        self.assertEqual(set(data), set(fields) | {
            "DOMAIN_CLIENT", "DOMAIN_SERVER", "MONGO_URI", "REDIS_URI",
            "OPENID_CLIENT_ID", "OPENID_ISSUER",
        })
        self.assertIn("{{ .documentdbUser | urlquery }}:{{ .documentdbPassword | urlquery }}@", data["MONGO_URI"])
        self.assertIn("redis://:{{ .valkeyPassword | urlquery }}@", data["REDIS_URI"])
        refs = {item["secretKey"]: item["remoteRef"] for item in delivery["data"]}
        for field in set(fields.values()) | {"documentdbUser", "documentdbPassword"}:
            record = "database" if field.startswith("documentdb") else "oidc" if field == "openidClientSecret" else "runtime"
            self.assertEqual(refs[field], {"key": f"addons/librechat/{record}", "property": field})
        admin = yaml.safe_load(resource(manifest, "ExternalSecret", "frontend-librechat-admin-panel-secret"))["spec"]
        self.assertEqual(admin["target"]["name"], "frontend-librechat-admin-panel-secret")
        self.assertEqual(admin["target"]["template"]["data"], {
            "ADMIN_PANEL_METRICS_SECRET": "{{ .adminPanelMetricsSecret }}",
            "SESSION_SECRET": "{{ .adminPanelSessionSecret }}",
        })
        self.assertEqual({item["remoteRef"]["key"] for item in admin["data"]}, {"addons/librechat/runtime"})

    def test_mcp_uses_login_token_and_chat_only_session_header(self) -> None:
        names = ("brave", "context7", "github")
        args = ["--set", "mcp-servers.enabled=true"]
        for name in names:
            args.extend(("--set", f"mcp-servers.catalog.presets.{name}.enabled=true"))
        config = yaml.safe_load(render_librechat_config(*args))
        self.assertEqual(set(config["mcpServers"]), set(names))
        for name, server in config["mcpServers"].items():
            with self.subTest(server=name):
                self.assertIs(server["requiresOAuth"], False)
                self.assertNotIn("oauth", server)
                self.assertEqual(server["headers"], {
                    "Authorization": "Bearer {{LIBRECHAT_OPENID_ACCESS_TOKEN}}",
                })
                self.assertEqual(server["requestHeaders"], {
                    "X-Session-ID": "{{LIBRECHAT_BODY_CONVERSATIONID}}",
                })
        disabled = yaml.safe_load(render_librechat_config(
            *args, "--set", "mcp-servers.catalog.presets.brave.enabled=false",
        ))
        self.assertEqual(set(disabled["mcpServers"]), {"context7", "github"})
        disabled = yaml.safe_load(render_librechat_config(*args, "--set", "mcp-servers.enabled=false"))
        self.assertNotIn("mcpServers", disabled)

    def test_speech_disabled_has_no_config_or_credentials(self) -> None:
        args = ("--set", "frontendLibrechat.speech.stt.auth.enabled=true",
                "--set", "frontendLibrechat.speech.tts.auth.enabled=true")
        config = render_librechat_config(*args)
        self.assertNotIn("speech:", config)
        self.assertNotIn("conversationMode:", config)
        self.assertNotIn("engineSTT:", config)
        self.assertNotIn("engineTTS:", config)
        self.assertNotIn("apiKey: \"\"", config)
        app = render_chart("app", extra_args=args).stdout
        self.assertEqual(resources_of_kind(app, "ExternalSecret"), [])
        shared = render_chart("shared", extra_args=args).stdout
        for direction in ("stt", "tts"):
            self.assertNotIn(f"LIBRECHAT_{direction.upper()}_API_KEY", config + app)
            self.assertNotIn(f"frontend-librechat-{direction}-secret", app + shared)

    def test_local_speech_scopes_egress_and_optional_credentials(self) -> None:
        for direction, host in (("stt", "10.20.30.40"), ("tts", "172.16.30.40")):
            for auth in (False, True):
                with self.subTest(direction=direction, auth=auth):
                    prefix = f"frontendLibrechat.speech.{direction}"
                    args = ("--set", f"{prefix}.enabled=true",
                            "--set-string", f"{prefix}.url=http://{host}:8000/v1/audio/{direction}",
                            "--set-string", f"{prefix}.model=speech-model",
                            "--set-string", f"{prefix}.voices[0]=voice-one",
                            "--set", f"{prefix}.auth.enabled={str(auth).lower()}")
                    config = render_librechat_config(*args)
                    self.assertNotIn("allowBrowserSTT:", config)
                    self.assertIn(f'allowedAddresses:\n      - "{host}:8000"', config)
                    self.assertIn(f"engine{direction.upper()}: external", config)
                    self.assertNotIn("conversationMode:", config)
                    app = render_chart("app", extra_args=args).stdout
                    policy = resource(app, "NetworkPolicy", "frontend-librechat-network-policy")
                    self.assertIn(f"cidr: {host}/32\n      ports:\n        - port: 8000\n          protocol: TCP", policy)
                    name = f"frontend-librechat-{direction}-secret"
                    env = f"LIBRECHAT_{direction.upper()}_API_KEY"
                    if auth:
                        self.assertIn(f'apiKey: "${{{env}}}"', config)
                        secret = resource(render_chart("shared", extra_args=args).stdout, "ExternalSecret", name)
                        self.assertIn("name: frontend-librechat-openbao-secret-store", secret)
                        self.assertIn(f"key: addons/librechat/external/speech\n        property: {direction}ApiKey", secret)
                        deployment = resource(app, "Deployment", "frontend-librechat")
                        self.assertIn(f"reload: frontend-librechat-secret,{name}", deployment)
                        self.assertIn(f"name: {name}\n                  key: {direction}ApiKey\n                  optional: false", deployment)
                    else:
                        self.assertIn('apiKey: ""', config)
                        self.assertNotIn(env, config + app)
                        self.assertNotIn(name, app + render_chart("shared", extra_args=args).stdout)
                    other = "tts" if direction == "stt" else "stt"
                    self.assertNotIn(f"frontend-librechat-{other}-secret", app)

    def test_gateway_stt_preserves_direct_mode_until_activation(self) -> None:
        self.assert_gateway_speech("stt", "stt-general", "transcriptions")

    def test_gateway_tts_preserves_direct_mode_until_activation(self) -> None:
        self.assert_gateway_speech("tts", "tts-german", "speech")

    def assert_gateway_speech(self, direction: str, model: str, operation: str) -> None:
        gateway_url = f"https://gateway.example.test/self-hosted/api/v1/audio/{operation}"
        gateway_ip = "192.0.2.10"
        prefix = f"frontendLibrechat.speech.{direction}"
        client = f"librechat-{direction}"
        voices = ("--set-string", f"{prefix}.voices[0]=voice-one") if direction == "tts" else ()
        direct_args = (
            *voices,
            "--set", f"{prefix}.enabled=true,{prefix}.auth.enabled=true",
            "--set-string", f"{prefix}.url=http://10.20.30.40:8000/v1/audio/{operation}",
            "--set-string", f"{prefix}.model=speech-model",
        )
        prepare_args = (*direct_args, "--set", f"{prefix}.gateway.prepare=true")
        self.assertEqual(render_librechat_config(*prepare_args), render_librechat_config(*direct_args))
        direct_app = render_chart("app", extra_args=direct_args).stdout
        prepared_app = render_chart("app", extra_args=prepare_args).stdout
        for kind, name in (
            ("Deployment", "frontend-librechat"),
            ("NetworkPolicy", "frontend-librechat-network-policy"),
        ):
            self.assertEqual(resource(prepared_app, kind, name), resource(direct_app, kind, name))
        prepared_shared = render_chart("shared", extra_args=prepare_args).stdout
        direct_shared = render_chart("shared", extra_args=direct_args).stdout
        self.assertEqual(
            yaml.safe_load(resource(prepared_shared, "ExternalSecret", f"frontend-{client}-secret")),
            yaml.safe_load(resource(direct_shared, "ExternalSecret", f"frontend-{client}-secret")),
        )
        oidc_secret = render_chart(
            "stt-gateway", namespace="auth-keycloak",
            extra_args=(*prepare_args, "--set", "stage=identity-secret"),
        ).stdout
        registration = render_chart(
            "stt-gateway", namespace="auth-keycloak-api-key-bridge",
            extra_args=(*prepare_args, "--set", "stage=registration"),
        ).stdout
        for manifest, name, suffix, field in (
            (prepared_shared, f"frontend-{client}-gateway-key", "key", "apiKey"),
            (oidc_secret, f"{client}-oidc", "oidc", "clientSecret"),
            (registration, f"{client}-verifier", "verifier", "apiKeySha256"),
        ):
            delivery = yaml.safe_load(resource(manifest, "ExternalSecret", name))
            self.assertEqual(delivery["spec"]["data"], [{
                "secretKey": field,
                "remoteRef": {"key": f"addons/librechat/gateway/{direction}/{suffix}", "property": field},
            }])
        grant = yaml.safe_load(resource(registration, "ConfigMap", f"{client}-grant"))
        permissions = ["llm:invoke", f"model:self-hosted/{model}:invoke"]
        self.assertEqual(yaml.safe_load(grant["data"]["grant.json"]), {
            "version": 2, "id": client, "name": client,
            "principal": {"kind": "service_account", "client_id": client},
            "permissions": permissions,
        })
        identity = render_chart(
            "stt-gateway", namespace="auth-keycloak", extra_args=(
                *prepare_args, "--set", "stage=identity",
                "--set-string", f"authKeycloak.agentgatewayClientRoles={{{','.join(permissions)}}}",
            ),
        ).stdout
        job = yaml.safe_load(resource(identity, "Job", f"{client}-oidc"))
        env = {
            item["name"]: item
            for item in job["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        self.assertEqual(yaml.safe_load(env["KC_GATEWAY_ROLE_SCOPE"]["value"]), permissions)
        self.assertEqual(env["KC_CLIENT_APPROVAL"]["valueFrom"]["configMapKeyRef"], {
            "name": "keycloak-product-values", "key": f"librechat{direction.title()}ServiceApproval.json",
            "optional": False,
        })

        args = (
            *voices,
            "--set", f"{prefix}.enabled=true,{prefix}.gateway.enabled=true",
            "--set-string", f"{prefix}.url={gateway_url},{prefix}.gateway.allowedUrl={gateway_url}",
            "--set-string", f"{prefix}.model=self-hosted/{model},{prefix}.gateway.egressIPv4={gateway_ip}",
        )
        config = render_librechat_config(*args)
        speech = yaml.safe_load(config)["speech"]
        endpoint = speech[direction]
        self.assertNotIn("tts" if direction == "stt" else "stt", speech)
        self.assertEqual(endpoint["allowedAddresses"], ["gateway.example.test:443"])
        self.assertEqual(endpoint["openai"], {
            "url": gateway_url,
            "model": f"self-hosted/{model}",
            "apiKey": f"${{LIBRECHAT_{direction.upper()}_GATEWAY_API_KEY}}",
            **({"voices": ["voice-one"]} if voices else {}),
        })
        app = render_chart("app", extra_args=args).stdout
        shared = render_chart("shared", extra_args=args).stdout
        name = f"frontend-{client}-gateway-key"
        deployment = resource(app, "Deployment", "frontend-librechat")
        pod_spec = yaml.safe_load(deployment)["spec"]["template"]["spec"]
        self.assertEqual(pod_spec["hostAliases"], [{"ip": gateway_ip, "hostnames": ["gateway.example.test"]}])
        env = {entry["name"]: entry for entry in next(
            container for container in pod_spec["containers"] if container["name"] == "librechat"
        )["env"]}
        for key in ("NO_PROXY", "no_proxy"):
            self.assertEqual(env[key]["value"], "gateway.example.test:443")
        self.assertIn(f"reload: frontend-librechat-secret,{name}", deployment)
        self.assertIn(f"name: {name}\n                  key: apiKey\n                  optional: false", deployment)
        delivery = resource(shared, "ExternalSecret", name)
        self.assertIn(f"key: addons/librechat/gateway/{direction}/key\n        property: apiKey", delivery)
        for direct in ("stt", "tts"):
            self.assertNotIn(f"frontend-librechat-{direct}-secret", app + shared)
            self.assertNotIn(f"LIBRECHAT_{direct.upper()}_API_KEY", config + deployment)
        policy = yaml.safe_load(resource(app, "NetworkPolicy", "frontend-librechat-network-policy"))
        default_policy = yaml.safe_load(resource(
            render_chart("app").stdout, "NetworkPolicy", "frontend-librechat-network-policy",
        ))
        self.assertEqual(policy["spec"]["egress"], [{
            "to": [{"ipBlock": {"cidr": f"{gateway_ip}/32"}}],
            "ports": [{"port": 443, "protocol": "TCP"}],
        }, *default_policy["spec"]["egress"]])

    def test_gateway_tts_cannot_fall_back_to_direct_provider(self) -> None:
        prefix = "frontendLibrechat.speech.tts"
        gateway_url = "https://gateway.example.test/self-hosted/api/v1/audio/speech"
        args = (
            "--set", f"{prefix}.enabled=true,{prefix}.gateway.enabled=true,{prefix}.allowExternal=true",
            "--set-string", f"{prefix}.url={gateway_url},{prefix}.gateway.allowedUrl={gateway_url}",
            "--set-string", f"{prefix}.model=self-hosted/tts-german,{prefix}.gateway.egressIPv4=192.0.2.10",
            "--set-string", f"{prefix}.voices[0]=voice-one",
        )
        for chart in ("app", "shared"):
            for flag, override, error in (
                ("--set-string", "url=http://10.20.30.40:8000/v1/audio/speech", "url must exactly match"),
                ("--set-string", "url=https://another.example.test/self-hosted/api/v1/audio/speech", "url must exactly match"),
                ("--set-string", f"url={gateway_url}/other,{prefix}.gateway.allowedUrl={gateway_url}/other",
                 "DNS HTTPS:443 audio/speech endpoint"),
                ("--set-string", "model=tts-german", "gateway requires model self-hosted/tts-german"),
                ("--set", "auth.enabled=true", "auth.enabled=false"),
            ):
                with self.subTest(chart=chart, override=override):
                    result = render_chart(chart, check=False, extra_args=(
                        *args, flag, f"{prefix}.{override}",
                    ))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)

    def test_speech_rejects_unsafe_urls_in_both_charts(self) -> None:
        urls = (
            "http://speech.example.invalid:8000/v1/audio/transcriptions",
            "http://8.8.8.8:8000/v1/audio/transcriptions",
            "http://127.0.0.1:8000/v1/audio/transcriptions",
            "http://169.254.169.254:8000/v1/audio/transcriptions",
            "http://10.20.30.256:8000/v1/audio/transcriptions",
            "http://010.20.30.40:8000/v1/audio/transcriptions",
            "http://10.20.30.40:65536/v1/audio/transcriptions",
            "http://10.20.30.40:0/v1/audio/transcriptions",
            "http://10.20.30.40/v1/audio/transcriptions",
            "http://10.20.30.40:8000/",
            "http://user:password@10.20.30.40:8000/v1/audio/transcriptions",
            "http://10.20.30.40:8000/v1/audio/transcriptions?key=value",
            "http://10.20.30.40:8000/v1/audio/transcriptions#fragment",
            "http://10.20.30.40:8000/${API_PATH}",
        )
        for chart in ("app", "shared"):
            for url in urls:
                with self.subTest(chart=chart, url=url):
                    result = render_chart(chart, check=False, extra_args=(
                        "--set", "frontendLibrechat.speech.stt.enabled=true",
                        "--set-string", "frontendLibrechat.speech.stt.model=speech-model",
                        "--set-string", f"frontendLibrechat.speech.stt.url={url}"))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("frontendLibrechat.speech.stt.url", result.stderr)

    def test_external_tts_requires_approval_https_model_and_voices(self) -> None:
        prefix = "frontendLibrechat.speech.tts"
        args = ("--set", f"{prefix}.enabled=true",
                "--set", f"{prefix}.allowExternal=true",
                "--set", f"{prefix}.url=https://speech.example.invalid/v1/audio/speech",
                "--set", f"{prefix}.model=speech-model",
                "--set", f"{prefix}.voices[0]=voice-one")
        config = render_librechat_config(*args)
        speech = config.split("speech:\n", 1)[1].split("interface:", 1)[0]
        self.assertNotIn("allowedAddresses:", speech)
        self.assertIn('voices: ["voice-one"]', speech)
        self.assertEqual(
            resource(render_chart("app", extra_args=args).stdout, "NetworkPolicy", "frontend-librechat-network-policy"),
            resource(render_chart("app").stdout, "NetworkPolicy", "frontend-librechat-network-policy"),
        )
        for chart in ("app", "shared"):
            for override in ("allowExternal=false", "model=", "voices[0]=",
                             "model=${SPEECH_MODEL}", "voices[0]=${SPEECH_VOICE}",
                             "voices[0]=ALL", "voices[0]=all", "voices[0]=aLl",
                             "provider=other", "url=http://speech.example.invalid/v1/audio/speech",
                             "url=https://speech.example.invalid:8443/v1/audio/speech"):
                with self.subTest(chart=chart, override=override):
                    result = render_chart(chart, check=False, extra_args=(
                        *args, "--set", f"{prefix}.{override}"))
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(prefix, result.stderr)

    def test_disabled_optional_features_grant_no_agent_capabilities(self) -> None:
        config = render_librechat_config(*DISABLE_OPTIONAL_CAPABILITIES)

        self.assertEqual(agent_capabilities(config), [])
        self.assertNotIn("\nmcpSettings:", config)
        self.assertNotIn("\nmcpServers:", config)

    def test_shared_rejects_invalid_routing_modes_even_without_mcp(self) -> None:
        for mode in ("unknown", ""):
            for enabled in ("true", "false"):
                with self.subTest(mode=mode, mcp=enabled):
                    result = render_chart(
                        "shared",
                        extra_args=(
                            "--set-string", f"canonicalEndpointRouting.mode={mode}",
                            "--set", f"mcp-servers.enabled={enabled}",
                        ),
                        check=False,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(
                        "canonicalEndpointRouting.mode must be internal-traefik or public-dns",
                        result.stderr,
                    )

    def test_shared_config_updates_trigger_app_restart(self) -> None:
        deployment = resource(
            render_chart("app").stdout, "Deployment", "frontend-librechat"
        )
        metadata = deployment.split("\nspec:", 1)[0]
        self.assertIn(
            "    configmap.reloader.stakater.com/reload: frontend-librechat-config-map\n",
            metadata,
        )
        self.assertIn(
            "        - name: config\n          configMap:\n"
            "            name: frontend-librechat-config-map\n",
            deployment,
        )
        self.assertIn(
            "              mountPath: /app/librechat.yaml\n"
            "              subPath: librechat.yaml\n",
            deployment,
        )


if __name__ == "__main__":
    unittest.main()
