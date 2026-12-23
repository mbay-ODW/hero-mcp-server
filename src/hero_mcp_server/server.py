"""HERO MCP Server – MCP-Tools für die HERO Handwerkersoftware."""

import json
import logging
from typing import Any

import jsonschema
import mcp.types as types
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server

import os

_log_level = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, _log_level, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(message)s",
)

from .client import file_upload_rest, graphql_query  # noqa: E402
from .fetch import (  # noqa: E402
    FALLBACK_FILENAME,
    fetch_url,
    guess_content_type,
    sanitize_filename,
)
from .oidc_guard import (  # noqa: E402
    allowed_client_ids,
    check_introspection,
    looks_like_non_access_token,
)

# ---------------------------------------------------------------------------
# Tool-Definitionen
# ---------------------------------------------------------------------------


async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="hero_create_project",
            description=(
                "Legt ein neues Projekt in HERO an via create_project_match-Mutation. "
                "Benötigt nur customer_id (Kontakt-ID aus hero_get_contacts) und measure_id "
                "(Gewerk, via `company { measures { id name } }`). Alle weiteren Pflicht-IDs "
                "(contact_id, company_id, partner_id, address_id) zieht der Server automatisch "
                "aus dem Kontakt bzw. dem Account. type_id ist optional (Default 1 = 'Projekt')."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "customer_id": {
                        "type": "string",
                        "description": "ID des Kunden/Kontakts (aus hero_get_contacts)",
                    },
                    "measure_id": {
                        "type": "string",
                        "description": "ID des Gewerks (via hero_graphql: `company { measures { id name } }`)",
                    },
                    "name": {
                        "type": "string",
                        "description": "Projektname (optional)",
                    },
                    "type_id": {
                        "type": "string",
                        "description": "Projekttyp-ID (optional, Default 1)",
                    },
                    "contact_id": {
                        "type": "string",
                        "description": "Abweichende Kontakt-ID (optional, Default = customer_id)",
                    },
                    "company_id": {
                        "type": "string",
                        "description": "Firmen-ID (optional, Default automatisch aus Account/Kontakt)",
                    },
                    "partner_id": {
                        "type": "string",
                        "description": "Partner-ID (optional, Default automatisch aus dem Account)",
                    },
                    "address_id": {
                        "type": "string",
                        "description": "Adress-ID (optional, Default automatisch aus dem Kontakt)",
                    },
                },
                "required": ["customer_id", "measure_id"],
            },
        ),
        types.Tool(
            name="hero_get_contacts",
            description="Listet Kontakte/Kunden aus HERO. Optional: Suchbegriff und Seitenanzahl.",
            input_schema={
                "type": "object",
                "properties": {
                    "search": {
                        "type": "string",
                        "description": "Suchbegriff (Name, E-Mail, …)",
                    },
                    "limit": {
                        "type": "integer",
                        "default": 20,
                        "description": "Anzahl Ergebnisse",
                    },
                    "offset": {"type": "integer", "default": 0},
                },
            },
        ),
        types.Tool(
            name="hero_get_projects",
            description="Listet Projekte aus HERO. Optional: Suchbegriff und Seitenanzahl.",
            input_schema={
                "type": "object",
                "properties": {
                    "search": {"type": "string"},
                    "limit": {"type": "integer", "default": 20},
                    "offset": {"type": "integer", "default": 0},
                },
            },
        ),
        types.Tool(
            name="hero_get_documents",
            description="Listet Dokumente (Angebote, Rechnungen, …) aus HERO.",
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "default": 20},
                    "offset": {"type": "integer", "default": 0},
                },
            },
        ),
        types.Tool(
            name="hero_get_calendar_events",
            description="Listet Termine aus dem HERO-Kalender.",
            input_schema={
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "default": 20},
                    "offset": {"type": "integer", "default": 0},
                },
            },
        ),
        types.Tool(
            name="hero_create_contact",
            description=(
                "Erstellt einen neuen Kontakt in HERO (create_contact-Mutation, CustomerInput). "
                "type unterscheidet Privat- und Firmenkontakt; bei vorhandener E-Mail wird per "
                "findExisting standardmäßig ein bestehender Kontakt wiederverwendet statt dupliziert."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": ["private", "commercial"],
                        "default": "private",
                        "description": "Kontakttyp: 'private' (Privatperson) oder 'commercial' (Firma)",
                    },
                    "email": {"type": "string"},
                    "first_name": {"type": "string"},
                    "last_name": {"type": "string"},
                    "company_name": {"type": "string"},
                    "phone_home": {"type": "string", "description": "Festnetz"},
                    "phone_mobile": {"type": "string", "description": "Mobilnummer"},
                    "street": {"type": "string"},
                    "city": {"type": "string"},
                    "zipcode": {"type": "string"},
                    "find_existing": {
                        "type": "boolean",
                        "default": True,
                        "description": "Bestehenden Kontakt wiederverwenden statt Duplikat anlegen",
                    },
                },
                "required": [],
            },
        ),
        types.Tool(
            name="hero_add_logbook_entry",
            description="Fügt einen Protokoll-Eintrag zu einem HERO-Projekt hinzu.",
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "ID des Projekts"},
                    "message": {"type": "string", "description": "Protokoll-Text"},
                },
                "required": ["project_id", "message"],
            },
        ),
        types.Tool(
            name="hero_get_logbook",
            description=(
                "Liest die Logbuch-/Historieneinträge (project_histories) eines HERO-Projekts. "
                "Nützlich als Dedup-Check VOR hero_add_logbook_entry (der eigentliche Eintragstext "
                "steht in `custom_text`). Optionaler `search_term` filtert serverseitig über den Text."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {
                        "type": "string",
                        "description": "ID des Projekts (project_match.id)",
                    },
                    "search_term": {
                        "type": "string",
                        "description": "Optionaler Textfilter über die Einträge",
                    },
                    "newest_first": {
                        "type": "boolean",
                        "default": True,
                        "description": "Neueste Einträge zuerst (Default). false = älteste zuerst.",
                    },
                    "limit": {"type": "integer", "default": 20},
                    "offset": {"type": "integer", "default": 0},
                },
                "required": ["project_id"],
            },
        ),
        types.Tool(
            name="hero_upload_document",
            description=(
                "Lädt eine Datei in die Dokumentenablage eines HERO-Projekts hoch. "
                "Dies ist EIN einziger Tool-Aufruf – nicht hero_graphql separat verwenden! "
                "BEVORZUGT `source_url` übergeben: einen kurzlebigen Download-Link "
                "(z. B. vom File-Relay, den andere MCPs wie Mail, Nextcloud oder Paperless "
                "liefern). Der Server holt die Datei selbst – der Inhalt muss dann NICHT "
                "als base64 durch den Chat. `data_base64` nur verwenden, wenn kein Link "
                "verfügbar ist. Genau eines von beiden angeben. Bei `source_url` können "
                "`filename` und `content_type` entfallen (werden aus der Antwort ermittelt). "
                "Intern zwei HERO-API-Schritte: "
                "(1) REST-Upload an /app/v8/FileUploads/upload (x-auth-token Header), "
                "(2) GraphQL-Mutation upload_document mit der zurückgelieferten UUID. "
                "Verwende dieses Tool für JEDE Datei (PDF, Bild, etc.) die einem Projekt "
                "(project_match) angehängt werden soll. Andere Tools sind nicht nötig."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "project_id": {
                        "type": "string",
                        "description": (
                            "ID des HERO-Projekts (project_match.id, z.B. '10295003'). "
                            "Bekommt man via hero_get_projects."
                        ),
                    },
                    "source_url": {
                        "type": "string",
                        "description": (
                            "Bevorzugt: Download-URL der Datei (https, z. B. ein "
                            "File-Relay-Link https://relay.bay-ram.de/f/…). Der Server "
                            "lädt die Datei selbst herunter. Nicht zusammen mit "
                            "data_base64 verwenden."
                        ),
                    },
                    "data_base64": {
                        "type": "string",
                        "description": (
                            "Nur falls kein Link verfügbar ist: vollständiger "
                            "Dateiinhalt als base64-kodierter String. Nicht zusammen "
                            "mit source_url verwenden."
                        ),
                    },
                    "filename": {
                        "type": "string",
                        "description": (
                            "Dateiname inklusive Erweiterung, z.B. 'angebot.pdf'. "
                            "Pflicht bei data_base64; bei source_url optional "
                            "(sonst aus Content-Disposition bzw. URL-Pfad)."
                        ),
                    },
                    "content_type": {
                        "type": "string",
                        "description": (
                            "MIME-Typ, z.B. 'application/pdf' oder 'image/jpeg'. "
                            "Optional: sonst aus der URL-Antwort bzw. der Dateiendung."
                        ),
                    },
                    "document_type_id": {
                        "type": "string",
                        "description": (
                            "Dokumenttyp-ID (optional, Default 551120 = 'Allgemein'). "
                            "Weitere via hero_graphql: document_types { id name }."
                        ),
                    },
                },
                "required": ["project_id"],
            },
        ),
        types.Tool(
            name="hero_graphql",
            description=(
                "Führt eine beliebige GraphQL-Abfrage direkt gegen die HERO API aus. "
                "Für Experten und individuelle Abfragen."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "GraphQL Query oder Mutation",
                    },
                    "variables": {
                        "type": "object",
                        "description": "Optionale GraphQL-Variablen",
                    },
                },
                "required": ["query"],
            },
        ),
    ]


# ---------------------------------------------------------------------------
# Tool-Handler
# ---------------------------------------------------------------------------


async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
    try:
        result = await _dispatch(name, arguments)
    except Exception as exc:
        result = {"error": str(exc)}
    return [
        types.TextContent(
            type="text", text=json.dumps(result, ensure_ascii=False, indent=2)
        )
    ]


async def _dispatch(name: str, args: dict[str, Any]) -> Any:
    if name == "hero_create_project":
        return await _create_project(args)
    if name == "hero_get_contacts":
        return await _get_contacts(args)
    if name == "hero_get_projects":
        return await _get_projects(args)
    if name == "hero_get_documents":
        return await _get_documents(args)
    if name == "hero_get_calendar_events":
        return await _get_calendar_events(args)
    if name == "hero_create_contact":
        return await _create_contact(args)
    if name == "hero_add_logbook_entry":
        return await _add_logbook_entry(args)
    if name == "hero_get_logbook":
        return await _get_logbook(args)
    if name == "hero_upload_document":
        return await _upload_document(args)
    if name == "hero_graphql":
        return await graphql_query(args["query"], args.get("variables"))
    raise ValueError(f"Unbekanntes Tool: {name}")


# ---------------------------------------------------------------------------
# Einzelne Implementierungen
# ---------------------------------------------------------------------------


def _to_int(value: Any) -> int:
    """HERO erwartet Int-IDs; MCP-Clients liefern sie oft als String."""
    return int(str(value).strip())


async def _create_project(args: dict[str, Any]) -> dict[str, Any]:
    """Legt ein Projekt via create_project_match an.

    create_project_match wirft eine InvalidPrimaryKeyException, wenn nicht der
    vollständige Primärschlüssel gesetzt ist. customer_id + measure_id allein
    reichen nicht – zusätzlich braucht es contact_id, company_id, partner_id,
    address_id und type_id. Diese werden hier automatisch ermittelt:
      - address_id / company_id  → aus dem Kontakt (customer_id)
      - partner_id / company_id  → aus dem Account (user.partner / company)
      - contact_id               → = customer_id (sofern nicht überschrieben)
      - type_id                  → Default 1 ('Projekt')
    Explizit übergebene IDs haben immer Vorrang.
    """
    customer_id = _to_int(args["customer_id"])

    # Kontakt- und Account-Stammdaten parallel beziehen.
    lookup = await graphql_query(
        """
        query ProjectDefaults($ids: [Int]) {
          contacts(ids: $ids) { id company_id address_id }
          user { partner { id } }
          company { id }
        }
        """,
        {"ids": [customer_id]},
    )
    contacts = lookup.get("contacts") or []
    contact = contacts[0] if contacts else {}
    account_company = (lookup.get("company") or {}).get("id")
    account_partner = ((lookup.get("user") or {}).get("partner") or {}).get("id")

    address_id = args.get("address_id") or contact.get("address_id")
    company_id = args.get("company_id") or contact.get("company_id") or account_company
    partner_id = args.get("partner_id") or account_partner

    missing = [
        label
        for label, val in (
            ("address_id", address_id),
            ("company_id", company_id),
            ("partner_id", partner_id),
        )
        if val is None
    ]
    if missing:
        raise RuntimeError(
            "Pflicht-IDs für create_project_match konnten nicht ermittelt werden: "
            f"{', '.join(missing)}. Prüfe, ob customer_id={customer_id} ein gültiger "
            "Kontakt ist, oder übergib die IDs explizit."
        )

    project_match_input: dict[str, Any] = {
        "customer_id": customer_id,
        "contact_id": _to_int(args.get("contact_id") or customer_id),
        "company_id": _to_int(company_id),
        "partner_id": _to_int(partner_id),
        "address_id": _to_int(address_id),
        "type_id": _to_int(args.get("type_id") or 1),
        "measure_id": _to_int(args["measure_id"]),
    }
    if args.get("name"):
        project_match_input["name"] = args["name"]

    query = """
    mutation CreateProjectMatch($project_match: ProjectMatchInput!) {
      create_project_match(project_match: $project_match) {
        id
        name
        project_nr
        display_id
      }
    }
    """
    return await graphql_query(query, {"project_match": project_match_input})


async def _get_contacts(args: dict[str, Any]) -> dict[str, Any]:
    # `search` filtert serverseitig über Name/E-Mail/Firma – MUSS in die Query,
    # sonst wird der Parameter still verschluckt und jede Suche liefert Seite 1.
    limit = int(args.get("limit", 20))
    offset = int(args.get("offset", 0))
    query = """
    query GetContacts($limit: Int, $offset: Int, $search: String) {
      contacts(first: $limit, offset: $offset, search: $search) {
        id
        nr
        first_name
        last_name
        email
        phone_home
        phone_mobile
        company_name
        address {
          street
          city
          zipcode
        }
      }
    }
    """
    # limit+1 anfragen, um has_more ehrlich bestimmen zu können.
    data = await graphql_query(
        query,
        {"limit": limit + 1, "offset": offset, "search": args.get("search")},
    )
    items = data.get("contacts") or []
    has_more = len(items) > limit
    return {
        "contacts": items[:limit],
        "count": min(len(items), limit),
        "offset": offset,
        "has_more": has_more,
    }


async def _get_projects(args: dict[str, Any]) -> dict[str, Any]:
    # `search` filtert serverseitig – ohne Einsetzen in die Query wird jede
    # Suche still ignoriert und liefert immer dieselbe erste Seite.
    limit = int(args.get("limit", 20))
    offset = int(args.get("offset", 0))
    query = """
    query GetProjects($limit: Int, $offset: Int, $search: String) {
      project_matches(first: $limit, offset: $offset, search: $search) {
        id
        name
        project_nr
        display_id
        measure { name }
        current_project_match_status { name }
        contact {
          first_name
          last_name
          email
          company_name
        }
        address {
          street
          city
          zipcode
        }
      }
    }
    """
    data = await graphql_query(
        query,
        {"limit": limit + 1, "offset": offset, "search": args.get("search")},
    )
    items = data.get("project_matches") or []
    has_more = len(items) > limit
    return {
        "project_matches": items[:limit],
        "count": min(len(items), limit),
        "offset": offset,
        "has_more": has_more,
    }


async def _get_documents(args: dict[str, Any]) -> dict[str, Any]:
    query = """
    query GetDocuments($limit: Int, $offset: Int) {
      customer_documents(first: $limit, offset: $offset) {
        id
        nr
        date
        created
        type
        document_type { name }
        status_code
        status_name
        value
        vat
        currency
      }
    }
    """
    variables = {
        "limit": args.get("limit", 20),
        "offset": args.get("offset", 0),
    }
    return await graphql_query(query, variables)


async def _get_calendar_events(args: dict[str, Any]) -> dict[str, Any]:
    query = """
    query GetCalendarEvents($limit: Int, $offset: Int) {
      calendar_events(first: $limit, offset: $offset) {
        id
        title
        start_at
        end_at
        description
      }
    }
    """
    variables = {
        "limit": args.get("limit", 20),
        "offset": args.get("offset", 0),
    }
    return await graphql_query(query, variables)


async def _create_contact(args: dict[str, Any]) -> dict[str, Any]:
    # create_contact erwartet ein CustomerInput (NICHT ContactInput). `type`
    # ist serverseitig Pflicht ('private' | 'commercial'). Die Adresse wird als
    # verschachteltes AddressInput übergeben – CustomerInput hat kein flaches
    # street/zipcode/city.
    contact_input: dict[str, Any] = {"type": args.get("type") or "private"}
    for field in (
        "email",
        "first_name",
        "last_name",
        "company_name",
        "phone_home",
        "phone_mobile",
    ):
        if args.get(field):
            contact_input[field] = args[field]
    if any(args.get(k) for k in ("street", "city", "zipcode")):
        contact_input["address"] = {
            "street": args.get("street", ""),
            "city": args.get("city", ""),
            "zipcode": args.get("zipcode", ""),
        }

    query = """
    mutation CreateContact($contact: CustomerInput, $findExisting: Boolean) {
      create_contact(contact: $contact, findExisting: $findExisting) {
        id
        first_name
        last_name
        company_name
        email
        company_id
        address_id
      }
    }
    """
    return await graphql_query(
        query,
        {
            "contact": contact_input,
            "findExisting": args.get("find_existing", True),
        },
    )


async def _add_logbook_entry(args: dict[str, Any]) -> dict[str, Any]:
    # add_logbook_entry nimmt ein LogbookEntryInput (target + target_id +
    # custom_text), KEINE losen project_id/message-Argumente. Der Rückgabetyp
    # History hat weder created_at noch message – nur { id } ist sicher.
    query = """
    mutation AddLogbookEntry($logbook_entry: LogbookEntryInput) {
      add_logbook_entry(logbook_entry: $logbook_entry) {
        id
      }
    }
    """
    return await graphql_query(
        query,
        {
            "logbook_entry": {
                "target": "project_match",
                "target_id": _to_int(args["project_id"]),
                "custom_text": args["message"],
            },
        },
    )


async def _get_logbook(args: dict[str, Any]) -> dict[str, Any]:
    # Logbuch = `project_match.histories` (das komplette Projekt-Logbuch inkl.
    # Kommentaren). WICHTIG: NICHT die Root-Query `project_histories` verwenden –
    # die filtert Kommentar-Einträge (type_code 9210, "Kommentar von …") still
    # heraus und liefert nur System-/Status-Zeilen. `project_match.histories`
    # entspricht dem, was das HERO-UI-Logbuch zeigt, und ist bereits
    # neueste-zuerst sortiert. Filter/Pagination hier client-seitig, da das Feld
    # keine Argumente akzeptiert.
    limit = int(args.get("limit", 20))
    offset = int(args.get("offset", 0))
    newest_first = args.get("newest_first", True)
    search = (args.get("search_term") or "").strip().lower()
    query = """
    query GetLogbook($pid: Int) {
      project_match(project_match_id: $pid) {
        histories {
          id
          created
          author_name
          type_code
          custom_title
          custom_text
          is_editable
        }
      }
    }
    """
    data = await graphql_query(query, {"pid": _to_int(args["project_id"])})
    pm = data.get("project_match") or {}
    items = pm.get("histories") or []  # bereits neueste-zuerst
    if not newest_first:
        items = list(reversed(items))
    if search:
        items = [
            h
            for h in items
            if search
            in f"{h.get('custom_text') or ''} {h.get('custom_title') or ''}".lower()
        ]
    total = len(items)
    window = items[offset : offset + limit]
    return {
        "project_histories": window,
        "count": len(window),
        "offset": offset,
        "newest_first": newest_first,
        "has_more": offset + limit < total,
    }


async def _upload_document(args: dict[str, Any]) -> dict[str, Any]:
    """Two-step upload to HERO:

    1. POST file as multipart/form-data to /app/v8/FileUploads/upload
       (x-auth-token) → returns {data: {uuid}}
    2. GraphQL mutation upload_document with file_upload_uuid + project_match_id

    Die Datei kommt entweder als ``data_base64`` oder wird über ``source_url``
    abgeholt (File-Relay-Vertrag, siehe fetch.py).
    """
    import base64

    source_url = (args.get("source_url") or "").strip()
    data_base64 = args.get("data_base64") or ""
    if bool(source_url) == bool(data_base64):
        raise ValueError(
            "Genau eines von 'source_url' (bevorzugt) oder 'data_base64' angeben."
        )

    filename = sanitize_filename(args.get("filename"))
    content_type = (args.get("content_type") or "").strip() or None
    if source_url:
        fetched = await fetch_url(source_url)
        file_data = fetched.data
        filename = filename or fetched.filename
        content_type = content_type or fetched.content_type
        if content_type == "application/octet-stream":
            content_type = None
    else:
        file_data = base64.b64decode(data_base64)
    if not filename:
        if not source_url:
            raise ValueError("'filename' ist bei data_base64 Pflicht.")
        filename = FALLBACK_FILENAME
    content_type = content_type or guess_content_type(filename)

    # Step 1: REST file upload
    upload_resp = await file_upload_rest(
        filename=filename,
        content_type=content_type,
        file_data=file_data,
    )
    # HERO antwortet {"status": "success", "data": {"uuid": ...}} – die uuid
    # liegt unter data.uuid, NICHT auf Top-Level. Fallback auf Top-Level für
    # den Fall, dass sich das Format wieder ändert.
    uuid = (upload_resp.get("data") or {}).get("uuid") or upload_resp.get("uuid")
    if not uuid:
        raise RuntimeError(f"file-uploads response missing 'uuid' field: {upload_resp}")

    # Step 2: attach uploaded file to project via GraphQL.
    # upload_document verlangt ein document_type_id (sonst 422
    # "document_type_id: Dieses Feld ist erforderlich"). Default 551120 =
    # "Allgemein" (base_type generic); überschreibbar via args.
    project_id = int(args["project_id"])
    doc_type_id = _to_int(args.get("document_type_id") or 551120)
    mutation = """
    mutation UploadDocument($uuid: String!, $projectId: Int!, $docTypeId: Int!) {
      upload_document(
        document: {
          project_match_id: $projectId
          type: "file_upload"
          document_type_id: $docTypeId
        }
        file_upload_uuid: $uuid
        target: project_match
        target_id: $projectId
      ) {
        id
        nr
        type
      }
    }
    """
    return await graphql_query(
        mutation,
        {"uuid": uuid, "projectId": project_id, "docTypeId": doc_type_id},
    )


# ---------------------------------------------------------------------------
# Einstiegspunkt
# ---------------------------------------------------------------------------


async def _on_list_tools(
    ctx: ServerRequestContext, params: types.PaginatedRequestParams | None
) -> types.ListToolsResult:
    return types.ListToolsResult(tools=await list_tools())


def _error_result(text: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)], is_error=True
    )


async def _on_call_tool(
    ctx: ServerRequestContext, params: types.CallToolRequestParams
) -> types.CallToolResult:
    """mcp 2.x prueft Argumente nicht mehr und wandelt Exceptions nicht mehr um."""
    arguments = params.arguments or {}
    tool = next((t for t in await list_tools() if t.name == params.name), None)
    if tool is not None:
        try:
            jsonschema.validate(arguments, tool.input_schema)
        except jsonschema.ValidationError as exc:
            return _error_result(f"Input validation error: {exc.message}")
    try:
        content = await call_tool(params.name, arguments)
    except Exception as exc:
        return _error_result(str(exc))
    return types.CallToolResult(content=content, is_error=False)


server = Server(
    "hero-mcp-server",
    instructions=(
        "MCP-Server für die HERO Handwerkersoftware (login.hero-software.de).\n\n"
        "Wichtige Hinweise zur Tool-Auswahl:\n"
        "- Datei-Uploads an Projekte: IMMER `hero_upload_document` verwenden – das ist ein "
        "einziger Aufruf, der intern den zweistufigen REST+GraphQL-Flow abwickelt. "
        "NICHT `hero_graphql` benutzen um den Upload manuell nachzubauen. "
        "Dateien bevorzugt als `source_url` (Download-Link, z. B. vom File-Relay) übergeben "
        "statt als `data_base64` – dann läuft der Inhalt nicht durch den Chat.\n"
        "- Projekte anlegen: `hero_create_project` (ruft die create_project_match-Mutation auf, "
        "benötigt customer_id + measure_id).\n"
        "- Kontakte anlegen: `hero_create_contact`.\n"
        "- Beliebige Queries/Mutations für Spezialfälle: `hero_graphql` als Fallback."
    ),
    on_list_tools=_on_list_tools,
    on_call_tool=_on_call_tool,
)


def main() -> None:
    import asyncio
    import os

    if os.getenv("MCP_TRANSPORT", "stdio") == "sse":
        _run_sse()
    else:
        asyncio.run(_run_stdio())


async def _run_stdio() -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(
            read_stream, write_stream, server.create_initialization_options()
        )


def _run_sse() -> None:
    import os
    import uvicorn
    from mcp.server.sse import SseServerTransport
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import Response
    from starlette.routing import Mount, Route

    import httpx as _httpx

    mcp_api_key = os.getenv("MCP_API_KEY", "")
    oidc_introspection_url = os.getenv("OIDC_INTROSPECTION_URL", "")
    oidc_client_id = os.getenv("OIDC_CLIENT_ID", "")
    oidc_client_secret = os.getenv("OIDC_CLIENT_SECRET", "")
    # Tokens are only accepted when they were issued to one of these clients.
    # Default: this server's own client. Without this check every active token
    # of the issuer, whichever client it belongs to, would be let in.
    oidc_allowed_clients = allowed_client_ids(
        oidc_client_id, os.getenv("OIDC_ALLOWED_CLIENT_IDS", "")
    )

    auth_configured = bool(mcp_api_key) or all(
        (oidc_introspection_url, oidc_client_id, oidc_client_secret)
    )
    # Fail closed: without any credentials configured the server must not start.
    # ALLOW_NO_AUTH=true is only for local development.
    if not auth_configured:
        if os.getenv("ALLOW_NO_AUTH", "").lower() not in ("1", "true", "yes"):
            raise SystemExit(
                "[auth] Neither MCP_API_KEY nor a complete OIDC triple configured - "
                "refusing to start (set ALLOW_NO_AUTH=true for local dev only)."
            )
        logging.warning("[auth] ALLOW_NO_AUTH set - ALL requests pass unauthenticated.")

    # Auth-Reihenfolge:
    # 1. Bearer {MCP_API_KEY}  → Claude Desktop / direkte API-Clients
    # 2. Bearer {JWT}          → Claude.ai via Authelia OIDC (Token Introspection)

    # Auth result: (ok, reason). `reason` is one of:
    #   None           – ok, no error
    #   "no_header"    – initial auth needed (no Bearer presented)
    #   "invalid_token" – token present but invalid/expired/wrong scheme;
    #                    triggers the OAuth refresh-token flow on the client
    async def _is_authorized(request: Request) -> tuple[bool, str | None]:
        logging.debug("Auth-Check: %s %s", request.method, request.url.path)
        if not auth_configured:
            logging.debug("ALLOW_NO_AUTH aktiv – Auth übersprungen")
            return True, None

        auth = request.headers.get("Authorization", "")
        if not auth:
            logging.warning(
                "Auth ABGELEHNT (no_header) für %s %s", request.method, request.url.path
            )
            return False, "no_header"

        # 1. Statischer Bearer Token (Claude Desktop)
        if mcp_api_key and auth == f"Bearer {mcp_api_key}":
            logging.info("Auth OK: statischer Bearer Token")
            return True, None

        if not auth.startswith("Bearer "):
            logging.warning(
                "Auth ABGELEHNT (wrong scheme) für %s %s",
                request.method,
                request.url.path,
            )
            return False, "invalid_token"

        # 2. JWT via Authelia OIDC Token Introspection (Claude.ai)
        if oidc_introspection_url and oidc_client_id and oidc_client_secret:
            jwt_token = auth[7:]
            if looks_like_non_access_token(jwt_token):
                logging.warning("[auth] DENY: not an access token")
                return False, "invalid_token"
            logging.info(
                "JWT erhalten, starte Introspection gegen %s", oidc_introspection_url
            )
            try:
                async with _httpx.AsyncClient() as http:
                    resp = await http.post(
                        oidc_introspection_url,
                        data={"token": jwt_token, "token_type_hint": "access_token"},
                        auth=(oidc_client_id, oidc_client_secret),
                        timeout=5.0,
                    )
                    if resp.status_code != 200:
                        logging.warning(
                            "[auth] DENY: introspection HTTP %s", resp.status_code
                        )
                        return False, "invalid_token"
                    ok, why = check_introspection(resp.json(), oidc_allowed_clients)
                    if ok:
                        return True, None
                    logging.warning("[auth] DENY: %s", why)
                    return False, "invalid_token"
            except Exception as e:
                logging.error("Introspection fehlgeschlagen: %s", e)
                return False, "invalid_token"
        else:
            logging.warning(
                "JWT empfangen aber OIDC nicht konfiguriert (OIDC_INTROSPECTION_URL fehlt?)"
            )
            return False, "invalid_token"

    def _unauthorized(reason: str | None) -> Response:
        """Build a proper 401.

        RFC 6750 §3: a `Bearer error="invalid_token"` challenge tells the
        OAuth client that its current token is no longer valid and that
        it should run the refresh-token flow before re-prompting the
        user. Without this header, Claude.ai cannot distinguish "token
        expired" from "no auth at all" and falls back to a full
        reconnect.

        However: when no Authorization header was sent at all, we
        deliberately omit WWW-Authenticate. Claude.ai's default OAuth
        discovery flow (which fetches /.well-known/oauth-authorization-
        server etc.) only kicks in when the 401 is a "naked" challenge
        without a Bearer realm hint. Sending `WWW-Authenticate: Bearer
        realm="…"` here makes the client treat the resource as plain
        Basic-Bearer and the discovery flow never runs.
        """
        if reason == "invalid_token":
            www = (
                'Bearer realm="hero-mcp", error="invalid_token", '
                'error_description="The access token expired or is invalid"'
            )
            return Response(
                "Unauthorized",
                status_code=401,
                headers={"WWW-Authenticate": www},
            )
        # no_header (or unknown) → no WWW-Authenticate, let the client
        # fall back to OAuth discovery as before.
        return Response("Unauthorized", status_code=401)

    sse = SseServerTransport("/messages/")

    async def handle_sse(request: Request):
        logging.debug("SSE-Verbindung eingehend von %s", request.client)
        ok, reason = await _is_authorized(request)
        if not ok:
            logging.warning("SSE abgewiesen – nicht autorisiert (%s)", reason)
            return _unauthorized(reason)
        logging.info("SSE-Verbindung akzeptiert")
        async with sse.connect_sse(
            request.scope, request.receive, request._send
        ) as streams:
            await server.run(
                streams[0], streams[1], server.create_initialization_options()
            )
        # Must return Response() – otherwise Starlette calls None() on disconnect
        # and logs "Exception in ASGI application" (MCP SDK ≥ 1.6 requirement)
        return Response()

    # Streamable-HTTP transport (current MCP spec). Modern Claude.ai sends
    # JSON-RPC over POST /sse (or POST /mcp) and expects STATEFUL session
    # handling – i.e. one `initialize` then many `tools/call` requests
    # sharing the same Mcp-Session-Id. A per-request stateless transport
    # rejects the second call with "Received request before
    # initialization was complete", which is what previously broke every
    # connector after the very first round-trip.
    #
    # StreamableHTTPSessionManager owns the long-lived task group and
    # session map. It must be entered exactly once per app via
    # `async with manager.run():` in a Starlette lifespan context.
    import contextlib
    from collections.abc import AsyncIterator

    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    async def handle_messages(scope, receive, send):
        """The /messages/ endpoint carries the client's JSON-RPC calls for an SSE
        session, so it needs the same check as every other route -- mounting
        SseServerTransport.handle_post_message directly bypasses _is_authorized."""
        req = Request(scope, receive=receive)
        ok, reason = await _is_authorized(req)
        if not ok:
            await _unauthorized(reason)(scope, receive, send)
            return
        await sse.handle_post_message(scope, receive, send)

    class _AlreadySent(Response):
        """No-op response. Used when the underlying handler has already
        streamed a complete HTTP response via the raw ASGI `send` callable
        (e.g. StreamableHTTPSessionManager.handle_request). Returning a
        normal Response from a Starlette endpoint would make Starlette
        try to send a *second* response and raise:
            RuntimeError: Unexpected ASGI message 'http.response.start'
            sent, after response already completed.
        """

        def __init__(self) -> None:
            super().__init__(content=b"", status_code=200)

        async def __call__(self, scope, receive, send):  # noqa: D401
            return  # response was already written by the inner handler

    session_manager = StreamableHTTPSessionManager(
        app=server,
        json_response=True,
        max_request_body_size=32 * 1024 * 1024,
    )

    async def handle_streamable_http(request: Request):
        ok, reason = await _is_authorized(request)
        if not ok:
            logging.warning(
                "Streamable-HTTP abgewiesen – nicht autorisiert (%s) reason=%s",
                request.url.path,
                reason,
            )
            return _unauthorized(reason)
        logging.debug(
            "Streamable-HTTP request eingehend (%s) von %s",
            request.url.path,
            request.client,
        )
        await session_manager.handle_request(
            request.scope, request.receive, request._send
        )
        return _AlreadySent()

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        async with session_manager.run():
            logging.info("StreamableHTTPSessionManager started")
            yield
            logging.info("StreamableHTTPSessionManager stopping")

    app = Starlette(
        routes=[
            # Streamable-HTTP (current spec) – Claude.ai uses this first.
            Route("/sse", endpoint=handle_streamable_http, methods=["POST"]),
            Route("/mcp", endpoint=handle_streamable_http, methods=["POST"]),
            # Classic SSE (Claude Desktop / older clients).
            Route("/sse", endpoint=handle_sse, methods=["GET"]),
            Mount("/messages/", app=handle_messages),
        ],
        lifespan=lifespan,
    )

    port = int(os.getenv("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    main()
