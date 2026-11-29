"""Outbound integrations: WhatsApp providers and Google Cloud services.

Every function here is called from the dispatch outbox worker, never from the
detection loop, so a slow or dead network can only delay a message — it can
never stall detection, the local alarm or the dashboard.
"""
