# SMART Launcher Integration POA

Date: May 25, 2026  
Target: Persist SMART/FHIR integration request templates and enable future `PUT/UPDATE` operations (including Appointment booking updates) via API Connect.

## 1. Goal

Build a configurable integration layer where request definitions are stored in DB and can be retrieved later for execution.

Minimum required fields from you:
- `module`
- `company`
- `type`
- `requestBody` (JSON)

Primary use cases:
- Store/retrieve SMART auth and FHIR request templates.
- Support future `PUT/UPDATE` for resources (example: `Appointment` booking updates).
- Keep version-aware templates by FHIR release (`r2`, `r3`, `r4`).

## 2. What Is Already Verified (Live)

From `https://launch.smarthealthit.org` (validated on May 25, 2026):
- JS app with runtime config in `env.js`.
- SMART discovery endpoint exists for R4:
  - `/.well-known/smart-configuration`
  - includes auth/token/introspect endpoints and SMART capabilities.
- FHIR endpoints are versioned:
  - R2: `https://launch.smarthealthit.org/v/r2/fhir` (FHIR `1.0.2`)
  - R3: `https://launch.smarthealthit.org/v/r3/fhir` (FHIR `3.0.1`)
  - R4: `https://launch.smarthealthit.org/v/r4/fhir` (FHIR `4.0.0`)
- `Appointment` supports `create`, `update`, `patch`, `read`, `delete`, `search-type` in R4 CapabilityStatement.

## 3. Where To Do What

## 3.1 Database Layer

Where:
- Your integration/config schema in the application DB.

What:
- Create a table for request templates (minimum + recommended fields).

How:
- Keep your 4 required columns, but add operational metadata for safety and maintainability.

Suggested table:

| Column | Type | Purpose |
|---|---|---|
| id | bigint/uuid PK | Unique template ID |
| module | varchar | Logical operation key (`SMART_TOKEN`, `FHIR_APPOINTMENT_UPDATE`) |
| company | varchar | Provider/system (`SMART Health IT`) |
| type | varchar | HTTP verb (`GET`, `POST`, `PUT`, `PATCH`) |
| requestBody | json/jsonb | Full request envelope (endpoint, headers, body, query, context) |
| fhir_version | varchar | `r2` / `r3` / `r4` |
| environment | varchar | `sandbox` / `dev` / `prod` |
| is_active | boolean | Active template flag |
| version_no | int | Template versioning |
| created_at / updated_at | timestamp | Audit timestamps |

If you must keep only the 4 original columns, put all extra metadata inside `requestBody.context`.

## 3.2 API Connect Layer

Where:
- Your API gateway/integration service.

What:
- Add template-management endpoints + execution endpoint.

How:
- Template management:
  - `PUT /integration-config/{module}/{company}/{type}` (upsert template)
  - `GET /integration-config/{module}` (latest active)
  - `GET /integration-config?company=&type=&fhirVersion=&environment=` (filter)
  - `GET /integration-config/{module}/history` (optional)
- Runtime execution:
  - `POST /integration-execute/{module}` -> fetch template -> inject runtime values -> execute outbound call.

## 3.3 Integration Runtime Layer

Where:
- Service responsible for calling external SMART/FHIR APIs.

What:
- Execute request templates safely and consistently.

How:
1. Load active template by `module` + optional `fhir_version`.
2. Merge runtime values:
   - auth token
   - patient ID / encounter ID
   - resource ID (for `PUT/PATCH`)
3. Validate outbound payload against expected schema.
4. Send HTTP request.
5. Log request/response metadata (without secrets).

## 4. JSON Format for `requestBody`

Use a single normalized envelope for all methods:

```json
{
  "endpoint": "https://launch.smarthealthit.org/v/r4/fhir/Appointment/4687628",
  "httpMethod": "PUT",
  "contentType": "application/fhir+json",
  "headers": {
    "Accept": "application/fhir+json"
  },
  "query": {},
  "pathParams": {
    "appointmentId": "{{appointmentId}}"
  },
  "body": {
    "resourceType": "Appointment",
    "id": "{{appointmentId}}",
    "status": "booked",
    "start": "2026-05-26T10:00:00Z",
    "end": "2026-05-26T10:30:00Z",
    "participant": [
      {
        "actor": {
          "reference": "Patient/{{patientId}}"
        },
        "status": "accepted"
      }
    ]
  },
  "auth": {
    "type": "bearer",
    "tokenSource": "runtime"
  },
  "context": {
    "moduleVersion": 1,
    "fhirVersion": "r4",
    "environment": "sandbox",
    "company": "SMART Health IT"
  }
}
```

## 5. Module Naming Convention (Recommended)

- `SMART_DISCOVERY_GET`
- `SMART_AUTHORIZE_GET`
- `SMART_TOKEN_POST`
- `FHIR_CAPABILITY_GET`
- `FHIR_APPOINTMENT_SEARCH_GET`
- `FHIR_APPOINTMENT_CREATE_POST`
- `FHIR_APPOINTMENT_UPDATE_PUT`
- `FHIR_APPOINTMENT_PATCH_PATCH`

This keeps retrieval and execution deterministic.

## 6. Appointment Booking Update Flow (PUT/UPDATE)

1. Get access token via SMART auth/token flow.
2. Retrieve current `Appointment/{id}` (optional but recommended to avoid overwriting unknown fields).
3. Build full Appointment resource for `PUT`.
4. Ensure URL ID == body ID.
5. Execute `PUT /Appointment/{id}`.
6. Store response metadata (`status`, `etag`, `lastUpdated`) for traceability.

When only partial update is needed, use `PATCH` and store a separate template module.

## 7. Security and Compliance Controls

- Never persist raw bearer tokens in DB templates.
- Mask secrets in logs (`Authorization`, client secret, assertion).
- Add allowlist for outbound hostnames (ex: `launch.smarthealthit.org`).
- Add timeout + retry policy (idempotent operations only).
- Keep template change audit (who changed what and when).

## 8. Validation and Testing Plan

- Unit tests:
  - template retrieval by `module/company/type`
  - template version activation logic
  - runtime variable substitution
- Contract tests:
  - verify SMART discovery endpoint parsing
  - verify FHIR Appointment create/update request shape
- Integration tests:
  - `POST Appointment` success path
  - `PUT Appointment/{id}` success path
  - expected failure paths: 401, 403, 404, 422

## 9. Rollout Plan

Phase 1:
- Create DB table + read/write APIs for templates.

Phase 2:
- Enable execute-by-module for GET/POST.

Phase 3:
- Add PUT/PATCH execution modules for Appointment.

Phase 4:
- Add audit/history/versioning and operational dashboards.

## 10. Definition of Done

- Can upsert and retrieve templates using `module/company/type`.
- Can execute live template-based request.
- Supports Appointment create and update flows.
- Logs and masking are in place.
- Tests pass for success and failure scenarios.

---

# Master Prompt for Any LLM

Use the prompt below as-is:

```text
You are a senior integration architect and backend engineer. I need a full implementation plan (no code changes yet) for integrating SMART-on-FHIR launcher data into our system.

Context:
- We use SMART Health IT launcher endpoint: https://launch.smarthealthit.org/
- We need to store integration request templates in DB and retrieve them later through API connect.
- Minimum DB fields required: module, company, type, requestBody (JSON).
- We also need future PUT/UPDATE functionality, especially Appointment booking updates.

Your tasks:
1) Produce a detailed POA with:
   - what needs to be done
   - where each task should be done (DB layer, API layer, runtime layer, security, testing)
   - how to do each step
2) Define a robust JSON format for requestBody that supports GET/POST/PUT/PATCH.
3) Propose module naming conventions for SMART auth + FHIR resource operations.
4) Provide API contract design for:
   - upsert template
   - get template(s)
   - get version history
   - execute by module
5) Include Appointment create/update/patch workflow and edge cases.
6) Include validation, security controls, audit strategy, and rollout phases.
7) Output should be implementation-ready documentation with headings, checklists, and acceptance criteria.

Constraints:
- Do not write application code.
- Be explicit and practical, not generic.
- Assume we need sandbox first, then production.
- Mention risks and mitigations.
- Include a final “Definition of Done”.
```


