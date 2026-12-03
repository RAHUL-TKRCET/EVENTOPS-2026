# EVENTOPS — Comprehensive System Architecture Document

**Platform:** AI-Powered Event Operations & Management Platform  
**Tagline:** *Run the event, not the paperwork.*  
**Author/Team:** Panch Pandavs  
**Version:** 2.0.0 (Universal Multi-Tenant SaaS & Personal Events)  
**Status:** Architecture Specification & Frontend Implementation Guide  

---

## 1. Executive Summary & Product Vision

**EVENTOPS** is a universal, multi-tenant Event Operations SaaS platform built to automate and coordinate mission-critical event logistics. While hackathons and collegiate tech symposiums serve as baseline verification scenarios, EVENTOPS is designed to support:

* **Educational Institutions:** Colleges, Universities, Schools, Training Centers
* **Commercial Enterprises:** Startups, Tech Companies, Corporate Retreats, Event Agencies
* **Civic & Non-Profit Organizations:** NGOs, Community Groups, Professional Associations
* **Independent Organizers:** Freelance educators, meetup founders, and workshop conveners

### Core Architectural Axioms
1. **Zero Paperwork:** Every desk check-in, scoring rubric, room assignment, kit handoff, and incident alert is digitized and validated via cryptographic QR codes.
2. **Strict RBAC & Tenant Isolation:** User interfaces, available actions, and data views are enforced via granular Role-Based Access Control at both the routing and component guard levels.
3. **Dual Workspace Paradigm:** Full multi-tenant Organization Mode alongside unconstrained, lightweight Personal Event Mode.
4. **Optimization Ready:** Frontend contracts and state layers are architected for plug-and-play integration with Python FastAPI, PostgreSQL RLS, and Google OR-Tools CP-SAT constraint solvers.

---

## 2. High-Level System Architecture

EVENTOPS operates on a modern 3-tier cloud architecture with real-time reactive clients, an API abstraction gateway, and an asynchronous optimization engine.

```mermaid
flowchart TD
    subgraph ClientLayer["Frontend Client Layer (Next.js 16 + React 19)"]
        UI["Web Application (Tailwind + Lucide)"]
        State["Zustand Store (Workspace & Role State)"]
        Guard["Route & Action RBAC Guard"]
        APIClient["API Abstraction Client (lib/api/*)"]
        UI --> State
        UI --> Guard
        Guard --> APIClient
    end

    subgraph APILayer["API Gateway & Service Layer (Target Architecture)"]
        Gateway["FastAPI Gateway / Reverse Proxy"]
        AuthSvc["Auth & Tenant Service (JWT / OTP)"]
        EventSvc["Event Operations Service"]
        RealtimeSvc["WebSocket / SSE PubSub Engine"]
        Gateway --> AuthSvc
        Gateway --> EventSvc
        Gateway --> RealtimeSvc
    end

    subgraph OptimizationLayer["AI & Constraint Solving Engine"]
        LLM["LLM Constraint Extractor"]
        Builder["Structured Constraint Builder"]
        CPSolver["Google OR-Tools CP-SAT Engine"]
        LLM --> Builder
        Builder --> CPSolver
    end

    subgraph StorageLayer["Data & Persistence Layer"]
        DB[("PostgreSQL Multi-Tenant (RLS)")]
        RedisCache[("Redis Cache & Broadcast Broker")]
    end

    APIClient --> Gateway
    EventSvc --> DB
    AuthSvc --> DB
    RealtimeSvc --> RedisCache
    EventSvc --> LLM
    CPSolver --> EventSvc
```

---

## 3. Dual Workspace Architecture: Organization vs. Personal Mode

A fundamental capability of EVENTOPS is allowing users to operate within formal corporate/institutional hierarchies or run independent, one-off events without creating dummy organizations.

```mermaid
flowchart TD
    User["Authenticated User Account"]
    User --> ModeCheck{"Select Workspace Mode"}
    
    ModeCheck -->|"Enterprise / Multi-Tenant"| OrgMode["Organization Mode"]
    ModeCheck -->|"Independent / Zero Setup"| PersonalMode["Personal Event Mode"]

    subgraph OrganizationWorkspace["Organization Mode Hierarchy"]
        OrgMode --> OrgNode["Organization (Tenant)"]
        OrgNode --> OrgEvents["Organization Events"]
        OrgEvents --> OrgOps["Role-Based Operations (Judges, Scanner Desks, Staff)"]
    end

    subgraph PersonalWorkspace["Personal Event Mode Hierarchy"]
        PersonalMode --> PersonalEvents["Personal Events (organizationId: null)"]
        PersonalEvents --> PersonalOps["Autonomous Operations (QR Badges, Evaluations)"]
    end
```

### Workspace Context Data Model
```typescript
// Organization Workspace Context
interface OrganizationEvent {
  id: string;
  organizationId: string; // Bound to tenant ID
  ownerId: string;
  isPersonalEvent: false;
}

// Personal Event Context
interface PersonalEvent {
  id: string;
  organizationId: null;   // Explicitly null - no fake tenant
  ownerId: string;        // Owned directly by user
  isPersonalEvent: true;
}
```

---

## 4. Role-Based Access Control (RBAC) Architecture

### 4.1. Role Matrix
The platform implements 9 dedicated roles. Access is never inherited through hierarchy; every role receives an explicit permission footprint.

| Role | Target Persona | Accessible Modules | Key Capabilities |
| :--- | :--- | :--- | :--- |
| **SUPER_ADMIN** | Platform Owners | Entire Platform | Multi-tenant governance, system health, tenant provisioning |
| **ORGANIZATION_ADMIN** | Dean, VP, Executive | Organization Dashboard | Multi-event oversight, billing, staff invitations, organization settings |
| **EVENT_ADMIN** | Ops Director | Event Dashboard | Round scheduling, room planning, OR-Tools execution, team approvals |
| **COORDINATOR** | Floor Lead | Floor / Live Ops | Scanner desks, attendance tracking, rapid incident escalation |
| **JUDGE** | Evaluator, Jury | Judge Portal | Assigned team scoring, rubric evaluation, live progress tracking |
| **VOLUNTEER** | Student volunteer | Volunteer Portal | Zone shifts, task checklist, QR badge validation |
| **PARTICIPANT** | Attendee, Student | Participant Portal | Digital QR pass, team roster, schedule, live rankings |
| **TECHNICAL_STAFF** | NetOps, AV Tech | Technical Staff Portal | Power readiness, networking, hardware inspection, AV rooms |
| **RESOURCE_MANAGER** | Catering, Swag lead | Resource Portal | Kit distribution, meal scanning, merchandise inventory |

### 4.2. Role Hierarchy & Assignment Flow
Privileged roles cannot be selected by self-registration. They require authorization via cryptographic invitation codes.

```mermaid
sequenceDiagram
    autonumber
    actor Admin as Event / Org Admin
    participant System as EVENTOPS Backend
    actor Judge as Invited Judge
    
    Admin->>System: Enter Name, Email, Expertise, Track
    Admin->>System: Generate Invitation (Role = JUDGE, Token = INV-JURY-2026)
    System-->>Admin: Cryptographic Invite Created
    Admin->>Judge: Send Link / Code (INV-JURY-2026)
    Judge->>System: Access /organizations/join with code
    System->>System: Validate Token, Organization & Bound Role
    System-->>Judge: Display Verified Organization & Role Preview
    Judge->>System: Confirm & Accept Membership
    System->>System: Enforce Role = JUDGE (No privilege elevation allowed)
    System-->>Judge: Redirect to /judge (Dedicated Jury Portal)
```

---

## 5. Frontend Architecture & Directory Structure

Built using **Next.js 16 (Turbopack)**, **React 19**, **Tailwind CSS**, and **Zustand**.

```text
eventops/
├── app/                                 # Next.js App Router
│   ├── (auth)/                          # Public auth routes (login, register, forgot-password)
│   ├── workspace/                       # Workspace Selection Hub
│   ├── organizations/                   # Create & Join organization flows
│   ├── personal-events/                 # Personal events hub & standalone event creation
│   ├── dashboard/                       # Executive & Event Operations Dashboard
│   ├── control-center/                  # Live telemetry & incident overview
│   ├── events/                          # Event creation, settings, criteria, timeslots
│   ├── teams/                           # Team management, member rosters, projects
│   ├── attendance/                      # Check-in registry & Camera QR Scanner
│   ├── venues/                          # Venue blueprints, rooms & bench layouts
│   ├── judges/                          # Jury panel management & domain pairing
│   ├── allocation/                      # AI Constraint Builder & OR-Tools Solver view
│   ├── rounds/                          # Round progression & live leaderboards
│   ├── volunteers/                      # Shift schedules & task distribution
│   ├── resources/                       # Inventory, meals & badge logistics
│   ├── incidents/                       # Escalation log & priority dispatch
│   ├── communication/                   # Broadcast notifications & alerts
│   ├── ai-assistant/                    # Natural language operations copilot
│   ├── super-admin/                     # Platform-wide governance portal
│   ├── judge/                           # Evaluator scoring portal
│   ├── participant/                     # Student / attendee portal
│   ├── technical-staff/                 # Facilities & hardware portal
│   └── resource-manager/                # Asset & meal handoff portal
├── components/
│   ├── layout/                          # AppShell, Topbar, Sidebar
│   └── ui/                              # OrganizationSwitcher, RoleSwitcher, QRCard, KPICard, RoomMap
├── lib/
│   ├── api/                             # API service clients (auth, events, allocation, ai, etc.)
│   ├── mock-data/                       # Realistic multi-tenant and personal event fixtures
│   ├── permissions.ts                   # Route-level RBAC access checker
│   └── utils.ts                         # Formatting and style utilities
├── store/
│   └── index.ts                         # Zustand global state (Workspace, Role, User, Active Event)
└── types/
    └── index.ts                         # Universal TypeScript interfaces and schemas
```

### Route-Level RBAC Protection Flow
```mermaid
flowchart TD
    Req["Incoming Route Navigation (e.g. /control-center)"]
    Guard["checkRouteAccess(role, pathname) in lib/permissions.ts"]
    Req --> Guard
    Guard --> Check{"Is Role in Allowed List?"}
    Check -->|"Yes"| Allow["Render Target View"]
    Check -->|"No"| Deny["Render AccessDenied Component & Redirect"]
```

---

## 6. End-to-End Operational Workflows

### 6.1. Attendee Check-In & Bench Allocation Workflow
```mermaid
sequenceDiagram
    autonumber
    actor Attendee as Participant
    actor Staff as Scanner Desk Volunteer
    participant Scanner as Camera QR Scanner (/attendance/scanner)
    participant Core as Attendance Engine
    participant Alloc as Venue Allocation System

    Attendee->>Staff: Presents Digital QR Badge (/participant/qr)
    Staff->>Scanner: Scans QR code with device camera
    Scanner->>Core: Verify cryptographic signature & team status
    Core->>Alloc: Check assigned bench / room
    Alloc-->>Core: Bench B-04 in Lab 301 Confirmed
    Core-->>Scanner: Display Success & Badge Verified
    Core->>Attendee: Update Realtime Status to "PRESENT"
```

### 6.2. AI Constraint & OR-Tools Optimization Pipeline
```mermaid
flowchart LR
    Prompt["Organizer Input:\n'Allocate 120 AI teams across 4 labs with 20 judges without domain bias'"]
    LLM["LLM Parser (lib/api/ai.ts)"]
    Constraints["Structured Constraint Set:\n- Room Capacity <= 40\n- Judge Expertise Match >= 80%\n- No Judge from Same Org"]
    Solver["OR-Tools CP-SAT Solver (lib/api/allocation.ts)"]
    Results["Optimal Allocation Matrix:\n- Teams to Benches\n- Judges to Evaluation Slots"]

    Prompt --> LLM
    LLM --> Constraints
    Constraints --> Solver
    Solver --> Results
```

---

## 7. Data Models & Entity Relationship

```mermaid
erDiagram
    ORGANIZATION ||--o{ ORGANIZATION_MEMBERSHIP : has
    ORGANIZATION ||--o{ EVENT : hosts
    USER ||--o{ ORGANIZATION_MEMBERSHIP : belongs_to
    USER ||--o{ EVENT : creates_personal
    EVENT ||--o{ ROUND : divides_into
    EVENT ||--o{ VENUE : contains
    EVENT ||--o{ TEAM : registers
    TEAM ||--o{ PARTICIPANT_MEMBER : includes
    ROUND ||--o{ EVALUATION_SCORE : assessed_by
    USER ||--o{ EVALUATION_SCORE : judges
    EVENT ||--o{ INCIDENT : reports
    VENUE ||--o{ BENCH : allocates

    ORGANIZATION {
        string id PK
        string name
        string type
        string subtype
        string plan
    }

    EVENT {
        string id PK
        string organizationId FK "Nullable for Personal Events"
        string ownerId FK
        boolean isPersonalEvent
        string name
        string status
        datetime startDate
    }

    USER {
        string id PK
        string name
        string email
        string role
    }

    TEAM {
        string id PK
        string eventId FK
        string name
        string status
        int benchNumber
    }
```

---

## 8. Extensibility & Future Backend Integration

The frontend is built with complete API decouplings. Replacing mock implementations with production microservices requires modifying only the `lib/api/*` directory:

1. **FastAPI Endpoints:** `lib/api/events.ts`, `lib/api/auth.ts`, `lib/api/allocation.ts` are 100% async and mirror FastAPI route conventions.
2. **PostgreSQL Relational Schema:** Tables for tenants, memberships, events, and allocations map directly to the interfaces in `types/index.ts`.
3. **WebSockets:** `lib/websocket/index.ts` provides a structured subscribe/publish interface for bidirectional real-time telemetry.
4. **CP-SAT Integration:** The constraint payload schema sent by `lib/api/allocation.ts` directly satisfies Google OR-Tools Python solver bindings.


## 9. Participant identity and multi-event enrollment model (clarified 2026-11-30)

**Status:** Logical domain clarification. This section does not assert that the current production schema already implements these relationships.

### 9.1 Separate the person account from event membership

The platform-level `USER` represents one person/account. An event-specific `EVENT_MEMBER` (repository implementation terminology: `EventMember`) represents that person's enrollment in one event.

Conceptual relationship:

```mermaid
erDiagram
    USER ||--o{ EVENT_MEMBER : enrolls_in
    EVENT ||--o{ EVENT_MEMBER : has
    USER {
        string id PK
        string email
        string name
    }
    EVENT {
        string id PK
        string name
        string status
    }
    EVENT_MEMBER {
        string id PK
        string userId FK
        string eventId FK
        string status
    }
```

A single User can therefore have separate memberships for Event A and Event B. Registration in a new event adds an event membership to the existing identity; it does not create a second platform account. Event membership and permissions remain event-scoped.

### 9.2 Existing-account linking must prove ownership

A normalized email match identifies a possible existing account; it is not sufficient authorization to link a new membership. Before attaching a new event enrollment to an existing User, require either:
- a short-lived, single-use email verification link/OTP delivered to the submitted address; or
- an already-authenticated session demonstrably bound to that same User.

Public registration responses must not reveal whether an account exists. The verification flow must be rate-limited, auditable, single-use, expiring, and safe to retry.

After proof, create or recover only the EventMember for the selected event. Preserve the existing password, global role, organization memberships, and other event memberships. If the email belongs to an existing staff/admin account, participant enrollment must not downgrade or elevate that account's role.

### 9.3 Participant workspace reads memberships, not URL assumptions

After authentication, the participant workspace loads the authenticated User's persisted event memberships from the backend. It displays only events the user is authorized to access, with each enrollment's own status. Event selection or an `eventId` query parameter is context, not permission. Every protected request must independently validate identity, active membership, event scope, ownership, and permission.

### 9.4 Integrity and migration guardrails

- Intended invariant: at most one event membership for a given User and Event.
- Make registration and verification idempotent under retries and concurrent requests.
- Inspect actual User/EventMember models, migrations, existing email normalization/uniqueness, and legacy duplicate data before changing constraints.
- Do not create a parallel registration table if the existing membership model can represent the lifecycle.
- Do not assume normalized email is already globally unique until verified in the current schema.
- Any production schema, RLS, grant, or policy change remains subject to the independent database/security approval gate.

### 9.5 Required architecture acceptance

Verify same-user multi-event enrollment, second-device ownership proof, same-event duplicate handling, privileged-role preservation, cross-event denial, participant-owned dashboard data, email failure/retry, and concurrent idempotency. Record CI, deployment, and live acceptance separately; this logical design is not implementation evidence.


## 10. Event-configurable participant and team registration (decision 2026-12-03)

**Approved product decision:** Each event independently configures which participant entry modes it accepts: individual registration, team registration, or both. This is an event policy, not a platform-wide toggle. The public registration route remains the entry point and must render the correct experience from the selected event's backend-provided registration configuration.

### 10.1 Registration mode

The logical event setting is:

- `INDIVIDUAL`: each person registers as an individual participant; do not create a Team merely to represent an individual.
- `TEAM`: a team captain initiates a team entry; the event's team-size and roster rules apply.
- `BOTH`: the visitor explicitly chooses individual or team entry. The individual path remains a valid standalone participant enrollment; the team path creates a team entry.

The backend is authoritative. The frontend must not assume a default mode when configuration is missing or invalid; it must show registration unavailable and direct the visitor to the organizer.

Optional event-level constraints may include minimum and maximum team size, whether a captain counts toward the size, roster completion deadline, and whether organizer approval is required. These are policy fields to be specified and validated by the backend, not hard-coded frontend constants.

### 10.2 Identity, event membership, and team membership are distinct

- `User` is the platform-wide person/account.
- `EventMember` is that person's enrollment in one event.
- `Team` is a team entry within one event.
- `TeamMember` links a person/enrollment to a team roster and must be event-consistent.

Every human participant in a team must have their own platform identity and an event-scoped `EventMember`; team membership must not replace identity or event enrollment. A team captain is a participant with a team-management responsibility, not a privileged platform role. Team membership never grants access to another event.

Current schema audit finding (main, 2026-12-03): `Event` has no registration-mode or team-size policy fields; `Team` is currently shaped around hackathon project metadata and requires `project_title`, `project_domain`, and `qr_code_token`; `TeamMember` stores roster details but has no `user_id` link. Do not assume these existing models already support the complete registration lifecycle. Prefer compatible extensions to the existing models over duplicate registration tables, but inspect all call sites, migrations, constraints and existing records before proposing a migration.

### 10.3 Proposed secure team-entry journey (requires confirmation)

Recommended journey for `TEAM` and the team branch of `BOTH`:

1. The captain enters their own participant details, team name, and the roster details required by the event.
2. The captain completes the six-digit email OTP flow for their own email.
3. The backend creates or reuses the captain's `User`, creates the captain's `EventMember`, creates the event-scoped `Team`, and records the captain's `TeamMember` association as one idempotent workflow.
4. Other roster members receive invitations to verify their own email addresses and claim/link their own participant identities. Do not let the captain's OTP verify ownership of other members' email addresses.
5. Each verified member is linked to their own `User`, `EventMember`, and `TeamMember` association. Team completeness/status is computed from event rules and verified roster state.
6. The participant dashboard displays the person's own event enrollment and team relationship, with captain-only actions enforced by backend permissions.

This is a recommended design, not yet a confirmed detailed policy. The project owner must decide whether every member must individually claim/verify, or whether the organizer permits captain-submitted unverified roster entries. If unverified roster entries are allowed, they must remain explicitly pending and must not create or link a User identity.

### 10.4 Public registration interface contract

- The page continues to identify itself as **Participant Registration**, never participant login.
- For `INDIVIDUAL`, show the participant details form and six-digit email verification.
- For `TEAM`, show a team registration path with captain details, team name, and roster collection based on event constraints; captain OTP verifies only the captain.
- For `BOTH`, show a clear choice between **Register as an individual** and **Register as a team** before rendering the corresponding form.
- Show event-provided team-size rules and required fields before submission.
- Preserve the event portal return link and event identity.
- After OTP verification, show the actual persisted result: individual registration, team created with roster pending, or team registration complete. Do not claim all members are registered merely because the captain submitted their names.
- Existing participant login remains a separate later action. An authenticated participant may use their verified session for their own enrollment, but a session does not verify other roster members.
- Unknown/missing registration configuration fails closed with an organizer-facing message.

### 10.5 Security and consistency invariants

- OTP is per person/email; one member's OTP cannot verify another member.
- A team and every TeamMember must belong to the same Event.
- Each team participant has at most one event enrollment for that event and cannot be attached by an unverified email match.
- A team captain cannot grant another person account access or change their role.
- Team size, roster edits, duplicate membership and team captain transfer are validated server-side.
- Retries and concurrent requests must not create duplicate Users, EventMembers, Teams, TeamMembers, invitations or email side effects.
- Team-only, individual-only and both-mode events must be tested, including closed/draft events and missing/invalid policy.
- No production schema, RLS, grants, or policy changes are authorized by this documentation decision. Any migration requires separate review, staging validation, and explicit approval.
