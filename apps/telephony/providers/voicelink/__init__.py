"""VoiceLink telephony provider.

Inbound-only, WS-streaming provider by design (confirmed with Amar
2026-09-23): VoiceLink's platform owns the number — a phone number is
routed to a "WebSocket Bot" in VoiceLink's own dashboard (Call Routing ->
Route Call: WebSocket Bot) — and streams the call directly to this
deployment's WebSocket URL. VoiceLink does expose an outbound `Add Lead`
REST API (``POST /v1/add_lead``, bearer or username/password auth), but
this integration does not use it, so ``config.py`` only calls
``register_inbound_provider("voicelink")`` (see ``apps.telephony.registry``)
and this package has no ``client.py``, ``application.py``, ``recording.py``,
``xml.py``, or ``service.py`` (see
``docs/developer/guides/adding-a-telephony-provider.md``).

Call-status pingbacks are normalised in ``webhooks.py`` (pure, no pipecat)
and consumed by ``apps/runtime/routes/telephony.py``'s ``/voicelink/status``.

Serializer requires pipecat and must be imported from
``apps.telephony.providers.voicelink.serializers``.
"""
