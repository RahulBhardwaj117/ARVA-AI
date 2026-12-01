# ARVA AI — live prototype demo script 

**Estimated live walkthrough:** 10–12 minutes, plus questions.  
**Audience:** final-year project evaluators.  
**Important boundary:** ARVA currently operates a persistent simulated GPU-infrastructure twin. It does not connect to or change real Kubernetes clusters or cloud GPU fleets.

## 1. Opening (about 40 seconds)

**Say:**

“Good morning. Our project is ARVA AI, an autonomous decision intelligence system for AI-computing infrastructure. As AI workloads grow, teams have to balance GPU capacity, queue delays, cost, energy use, deadlines, and reliability. Monitoring can show that a problem exists, but it does not always help an operator compare safe responses. ARVA brings those steps together: it observes a simulated infrastructure, forecasts pressure, identifies risks, compares possible actions, and records a policy-governed decision. I’ll show the complete flow, from the operating dashboard through a disruption and recovery, and then show how the system keeps an audit trail.”

**Point out:** The product is designed as a decision-support and controlled-action prototype; “autonomous” does not mean it is currently controlling real production infrastructure.

## 2. Feature walkthrough

### A. Public landing page and sign-in (about 45 seconds)

**Where I am:** Landing page, `/`; sign-in page, `/login`.

**Action:** Point to the Observe → Predict → Compare → Govern → Act loop on the landing page. Click **Operator sign in**. Keep `admin@arva.local`, enter `ArvaDemo!2026`, and click **Sign in securely**.

**Say:**

“The landing page gives the high-level decision loop. I’ll sign in as the seeded demo administrator. The six demo roles share this development password, but roles have different permissions. The interface sends these credentials to the API; it is not just a decorative login screen.”

**Point out:** The login form validates the fields and gives an error if authentication fails. The left navigation groups pages into operations, intelligence, and governance; it also shows the organization’s current deployment mode.

**Under the hood:** The API verifies a password stored as an Argon2 hash and issues a signed session token in an HTTP-only cookie. Protected data requests are scoped to the signed-in user’s organization.

### B. Command center (about 1 minute)

**Where I am:** `/dashboard`.

**Action:** Pause on the GPU utilization, queue pressure, SLA success, and simulated spend cards. Point to the utilization timeline and recent decision feed. If the timeline is empty, click **Advance 10 minutes** once and allow the page to refresh.

**Say:**

“This is the command center. These cards summarize the current twin: how much GPU capacity is allocated, how much demand is waiting, the measured SLA result, and simulated cost and energy. The chart shows telemetry over simulation time. The decision feed is empty until the system has generated decisions, so I can advance the twin once to produce another measured state.”

**Point out:** These values come from the backend’s current persisted simulation state; they are not fixed dashboard mock numbers. The header’s event status indicates the live-update connection, while the page also refreshes its API queries periodically.

**Under the hood:** The summary and time-series data are read from the FastAPI service. The simulation tick updates workload state and derived telemetry in the digital twin.

### C. Infrastructure, cluster detail, and nodes (about 1 minute)

**Where I am:** `/infrastructure`, a cluster detail at `/infrastructure/{clusterId}`, and `/nodes`.

**Action:** Click **Infrastructure**. Point to a cluster’s region, provider, health, carbon-intensity value, and power limit. Click one cluster name to open its detail page and point to its nodes. Then click **Node explorer**.

**Say:**

“Here I can see the three seeded clusters, then drill into one cluster and inspect the nodes that belong to it. The node view exposes state, GPU count and allocation, temperature, and memory. This gives the decision engine a view of capacity and constraints across different simulated hardware.”

**Point out:** The cluster names link to detail pages; the node and cluster inventory is real application data seeded into PostgreSQL. The provider and regional values describe the twin and do not indicate a live cloud connection.

**Under the hood:** The UI requests organization-scoped cluster and node records from the API. Fifteen heterogeneous nodes and three GPU profiles are included in the deterministic seed.

### D. Workload lifecycle (about 1 minute)

**Where I am:** `/workloads`.

**Action:** Point to the workload table and its type, state, priority, GPU request, remaining time, and accrued cost. If comfortable creating extra demo data, click **Submit workload** once; otherwise do not click it. If clicked, point out the new “Interactive fine-tuning request” row after refresh.

**Say:**

“This page shows workloads as they move through the simulated lifecycle: queued, running, completed, or failed. The table helps relate a scheduling decision back to an actual request and its progress. There is also a submit action; for this demo it adds a two-GPU, 48-gigabyte fine-tuning workload for 90 minutes at priority 80 to the twin.”

**Point out:** The submit button uses the first seeded team automatically. It is a fixed demo action, not a form where I can enter arbitrary workload details. A reset removes API-submitted workloads and restores the seeded set.

**Under the hood:** The backend validates workload fields, checks the team, persists the workload, and lets the simulator’s scheduler place it when resources permit.

### E. Forecasting and risk center (about 1 minute)

**Where I am:** `/forecasting`, then `/risks`.

**Action:** On Forecasting, point to the queue-history chart and forecast table. Click **Run forecast pipeline** once, then wait for refresh. Next click **Risk center** and point to the severity, probability, horizon, and status columns.

**Say:**

“The forecasting page estimates future pressure from observed simulation history. I can run the forecast pipeline and inspect the prediction, bounds, confidence, and model name. The risk center turns signals into items an operator can prioritize—for example, capacity, queue, cost, or reliability—with a probability and time horizon.”

**Point out:** Forecast algorithm choice depends on history available: the code uses a last-value baseline with sparse history, linear regression with more data, and random forest with at least 24 observations. These are baseline models and not claims of production-grade prediction accuracy. If risk rows are empty, say: ‘This current state has not produced open risks yet; the page is ready to show them when the evidence crosses the detector’s thresholds.’

**Under the hood:** Forecasts and risks are computed and persisted by backend services from telemetry; they are not generated by a third-party AI API.

### F. Decisions and policy guardrails (about 1 minute)

**Where I am:** `/decisions`, then `/policies`.

**Action:** Click **Generate alternatives**. Wait for the success notice and refreshed decision list. Read one decision’s status, confidence, rationale, and approval state. Scroll to **Candidate plans behind each decision** to compare FIFO, priority, fair share, bin packing, deadline aware, and ARVA optimizer results; point out the selected plan and solver status. Do not click **Execute**, **Approve**, or **Reject** unless you have prepared and intentionally want that state change. Then open **Policies** and point to the active-policy badge and rules JSON.

**Say:**

“Now the system evaluates candidate responses using the current state and its constraints. The decision record keeps the rationale and confidence, and it shows whether approval is required. Policies define the allowed operating envelope; here I can inspect which policy is active and the guardrails it contains. I’m showing these controls without executing a plan, because the purpose of this walkthrough is to demonstrate safe evaluation in simulation.”

**Point out:** The decision card represents the chosen recommendation; the candidate-plan comparison below it shows the other strategies evaluated for that same decision. Plan generation evaluates FIFO, priority, fair-share, bin-packing, deadline-aware, and ARVA optimizer alternatives. The ARVA optimizer uses OR-Tools CP-SAT for constrained placement and has a deterministic fallback. Actions are subject to deployment mode and role permissions; execution still affects only the twin.

**Under the hood:** The service persists candidate plans, policy validation, decision status, actor, and outcome. The policy page includes activation controls; do not change the active policy during the demo.

### G. Simulation and incident recovery (about 1 minute)

**Where I am:** `/simulation`.

**Action:** Point to the simulation time and summary. Point to **Start**, **Pause**, **Step**, **8× speed**, and **Reset** without activating them. Point to the four incident buttons—demand spike, urgent workload, cost spike, and node failure—and the recovery cards. For the safest short demo, leave this page unchanged. If a prepared disruption is already present, show its details and **Recover and replan** button without clicking.

**Say:**

“This is the digital-twin control surface. It can advance or pause simulated time and inject repeatable disruptions. The incident record captures what happened, and recovery can restore an eligible node and replan affected work. For this live presentation I’m showing the controls, rather than triggering a new failure, so we preserve a clean and predictable walkthrough.”

**Point out:** These incidents are simulated and reproducible. Reset is destructive to the current demo state: it removes injected and API-submitted workloads, restores the canonical 200 workloads and prices, and clears operational results. Use it only during preparation or after the presentation.

**Under the hood:** A backend worker can advance running simulations. Checkpoints, incident records, recovery, telemetry, and replanning are part of the persistent twin workflow.

### H. Scheduler experiment and model monitoring (about 1 minute)

**Where I am:** `/experiments`, then `/models`.

**Action:** On Experiments, point to a saved experiment’s winner and scheduler metrics. If none exists and time permits, click **Run scheduler benchmark** once and wait for results. Then open **Model monitoring** and point to task, algorithm, version, state, and update time.

**Say:**

“Experiments compare scheduler strategies against the same snapshot, so one strategy does not get an easier workload than another. The results include a winner and measurements such as jobs placed, estimated cost, and energy. Model monitoring shows which forecasting algorithms and versions are registered, so predictions have visible provenance.”

**Point out:** The benchmark is a real computation over the simulator’s current state, not a prerecorded result. If an experiment takes too long, use an existing saved result or continue without one; don’t claim a winner that is not visible.

**Under the hood:** Experiments replay the same running and queued demand against the same ready fleet for each scheduler. The random seed and optimizer search are configured for repeatability.

### I. Replay, audit, and settings (about 1 minute)

**Where I am:** `/replay`, `/audit`, and `/settings`.

**Action:** Open **Replay** and point to recent timestamp, actor, action, target, and outcome rows. Open **Audit log** to show the fuller audit table. Finish at **Settings** and point to the four deployment modes. Do not activate another mode.

**Say:**

“Replay and audit make actions reviewable: we can see who did what, when, and with what recorded outcome. Settings make the execution boundary explicit. Simulation changes only the twin; recommendation records a suggestion; approval waits for an authorized operator; controlled autonomy allows only policy-approved, low-risk actions. I’ll leave this project in simulation mode.”

**Point out:** Replay currently presents audit-event records alongside decisions; it is not a video-like timeline player. Audit rows are append-only in the application model. Only the administrator role can manage users and policies; auditors can view audit data, and viewers have read-only platform access.

## 3. Tech overview (about 1–2 minutes)

**Where I am:** Stay on Settings or return to the architecture diagram in the project presentation.

**Say:**

“The frontend is React 19 with TypeScript, using Vinext for a Next-style application surface and Vite for the build. TanStack Query handles server data, and the interface uses charts for telemetry and experiment results. The backend is FastAPI, a Python framework that exposes REST endpoints and authenticated WebSocket event channels. PostgreSQL stores the organization, users, simulated infrastructure, workloads, forecasts, risks, plans, decisions, incidents, experiments, and audit records. Redis carries runtime events and live updates, while a separate worker advances simulations in the background. Docker Compose brings the frontend, API, worker, PostgreSQL, and Redis together for local setup. The optimizer uses OR-Tools CP-SAT, with a deterministic fallback; forecasting uses scikit-learn baselines. We chose this structure to keep the prototype repeatable, inspectable, and easy to run locally.”

**Diagram to show:** Use the architecture diagram in `README.md` or the project presentation: browser → Vinext/React → FastAPI; PostgreSQL as source of truth; Redis for event fan-out; simulation worker; and the twin → telemetry → forecast → risk → plans → policy → decision → outcome loop.

## 4. Prototype status (about 40 seconds)

**Say:**

“The current prototype has working login, role checks, seeded organization data, persisted simulation state, workload actions, forecasts, risk detection, scheduler alternatives, policy checks, decisions, experiments, incidents, recovery, audit records, and live event channels. The demo data represents simulated clusters and workloads; it is not connected to real GPUs. Forecasting uses baseline models, not an external generative-AI service. Checkpoint storage is represented by mock storage URIs, so it is not a production checkpoint store. The next stage is to validate the decision quality with domain users, strengthen production deployment and monitoring, and only then design and safety-review a real infrastructure adapter.”

**Point out:** The repository’s final-verification notes report passing local tests, builds, and runtime checks on the recorded verification date. That is evidence for the checked environment, not proof that every possible use is defect-free. A private frontend deployment exists; a remotely usable public control plane still needs a separately hosted HTTPS API.

## 5. Closing (about 30 seconds)

**Say:**

“To summarize, ARVA turns infrastructure telemetry into forecasts, evidence-backed risks, comparable plans, and governed decisions that can be measured inside a repeatable digital twin. The value of this prototype is bringing prediction, optimization, safety rules, and auditability into one flow. Our next step is to test it with realistic operator feedback and prepare a reviewed path toward real infrastructure integration. Thank you. I’m happy to take your questions.”

## Pre-demo checklist

- Start Docker Desktop, then run `.\arva.ps1 start` from the project root, or double-click `ARVA.cmd` and choose **Start ARVA AI**. The launcher builds/starts the five services, waits for health checks, and opens the site.
- Open `http://localhost:3000` in the presentation browser. Keep `http://localhost:8000/ready` available in a second tab to check API/database/Redis readiness, and optionally `http://localhost:8000/docs` for technical questions.
- Sign in once before the audience arrives with `admin@arva.local` / `ArvaDemo!2026`. Confirm the deployment mode is **simulation**.
- For a clean seeded state, run `.\arva.ps1 reset` before the demo, then `.\arva.ps1 check`. Reset is destructive to local demo operations and restores the canonical dataset; don’t run it during the presentation.
- If you want a rich, measured disruption-and-recovery story instead of the cautious walkthrough above, run `.\arva.ps1 demo` before presenting. It resets and advances the twin, injects disruptions, runs a scheduler comparison, recovers a node, and prints results. Then sign in and browse the prepared state. Because this mutates the twin and runs the scripted flow, do not also reset after it unless you intend to discard those results.
- Keep the browser zoom readable, close unrelated tabs, disable notifications, and have the architecture diagram and one or two screenshots of the expected pages available offline.

## Demo data plan

Use the seeded administrator account: `admin@arva.local` / `ArvaDemo!2026`.

- Default baseline: three clusters, 15 nodes, three GPU profiles, three teams, and 200 deterministic workloads. Exact KPI values depend on simulation state; read them from the screen rather than memorizing them.
- Optional workload action: click **Submit workload** once. The UI creates `Interactive fine-tuning request`, type `fine_tuning`, first seeded team, 2 GPUs, 48 GB minimum GPU memory, 90 minutes, priority 80. Don’t click twice.
- Optional forecast action: click **Run forecast pipeline** once. Present the returned model name, prediction, bounds, and confidence as shown; don’t promise a specific algorithm unless the model field confirms it.
- Optional decision action: click **Generate alternatives** once. Show visible decisions; do not execute/approve/reject during this short demo.
- Optional benchmark: click **Run scheduler benchmark** once. It uses the current twin snapshot and default scheduler set. Report only the values that appear in the UI.
- Official prepared scenario: `.\arva.ps1 demo` resets first, advances a 90-minute baseline, injects a demand spike, urgent workload, 45% price increase, and node failure, compares six schedulers, recovers the failed node, advances ten more minutes, then prints measured results. Recorded results in `docs/final-verification.md` are examples from that verification run; the current run’s printed values are the source of truth.

## If something breaks

| What happens | Recovery on stage |
| --- | --- |
| Frontend does not load | Say, “The local services are still starting, so I’ll show the prepared screenshots while they finish.” Use the offline screenshots and architecture diagram; avoid restarting services in front of the audience. |
| Login fails | Check `/ready` and the demo credentials. Use a pre-authenticated browser session if available; otherwise switch to screenshots and describe the actual login flow. Never invent a successful login. |
| A page shows loading/error | Click **Refresh** once, then use the prepared screenshot. Explain that page data is API-backed and the API is temporarily unavailable. |
| Event status says reconnecting | Continue using the periodic REST refresh and current page values. Explain that live event delivery is reconnecting; don’t claim a live stream until it says it is live. |
| Forecast or decision action errors | Stop retrying repeatedly. Show the existing table/screenshot, name the intended action, and say the action did not complete in this run. |
| Benchmark takes too long | Skip the new run and show a prior persisted result or the measured-results screenshot. Be explicit whether it is from the current run or a recorded verification run. |
| Incident/recovery action errors or you clicked the wrong thing | Do not press Reset during the talk. Continue to audit/replay and use screenshots; run the reset/check workflow after the audience leaves. |
| Blank table or no open risks/decisions | Use the built-in empty state as evidence that the page does not fabricate rows. Trigger the matching action only if time allows; otherwise move on and say the current state has no records to display. |

## Top 10 likely questions

1. **What problem does ARVA solve?**  
   It prototypes a loop for observing simulated AI compute infrastructure, forecasting pressure, comparing scheduler responses, and recording governed decisions and outcomes.

2. **Why this stack?**  
   React/TypeScript supports an interactive typed UI; FastAPI gives a clear Python API for simulation and optimization libraries; PostgreSQL persists domain state; Redis supports events; Docker Compose makes the full demo reproducible on a developer machine.

3. **Is the AI really deciding or is this a mockup?**  
   The domain state and actions are backed by application services. Forecasting uses last-value, linear-regression, and random-forest baselines; scheduling includes heuristics and an OR-Tools CP-SAT optimizer. It is a prototype, not a trained general-purpose AI agent, and its infrastructure is simulated.

4. **Does it control real GPUs or Kubernetes?**  
   No. The implemented infrastructure adapter is the persistent digital twin. There is no production Kubernetes or cloud control-plane integration in this prototype.

5. **What exactly is simulated or mocked?**  
   Cluster/node/GPU state, workloads, cost/energy, failures, and recovery are modeled in the twin. Checkpoint records currently use `mock://` storage URIs, not an actual checkpoint object store. The landing page’s status labels are presentation copy, not an independent health proof.

6. **How are data and access secured?**  
   The code uses Argon2 password hashing, signed expiring tokens, HTTP-only cookies for browser login, organization-scoped API services, a six-role permission matrix, request limits, security headers, and append-only audit rows. This is not a claim of a production security certification; deployment still needs TLS, managed secrets/services, backups, and review.

7. **What can each role do?**  
   The roles are administrator, infrastructure operator, AI engineer, researcher, viewer, and auditor. The administrator has all defined permissions; infrastructure operators can operate the platform and simulation; engineers and researchers can submit workloads, view platform data, and run experiments; viewers have platform read access; auditors can view platform and audit data. The API enforces the permissions; not every navigation item is hidden per role.

8. **How does it scale?**  
   The current prototype runs as a modular monolith plus a worker, backed by PostgreSQL and Redis. It has no demonstrated production-scale benchmark. Scaling would require measured load testing, service/resource sizing, database and event-fabric tuning, and possibly splitting workloads after bottlenecks are known.

9. **How do you know the optimizer is better?**  
   Experiments replay the same queue and ready-fleet snapshot across schedulers and report measured metrics. A recorded verification run showed results for that seeded scenario; it does not prove ARVA wins for every workload, policy, or real cluster.

10. **What is next?**  
    Validate assumptions and metrics with operators, improve forecast evaluation and operational monitoring, add a real checkpoint store if needed, run security and scale reviews, then design a narrowly scoped infrastructure adapter with explicit safeguards and human approval.

## Speaking tips

- Slow down on the four dashboard KPIs; give the audience a few seconds to read each value.
- Pause on the cluster detail and workload table so the link between fleet capacity and queued work is clear.
- Say “simulated” every time a claim could otherwise sound like live production infrastructure.
- On forecasts and risks, explain one visible row, not every column. Distinguish an empty state from an error.
- When describing CP-SAT, say “a constraint solver that searches for a feasible placement under resource limits”; avoid diving into equations unless asked.
- Do not narrate while a long action is loading. Click once, pause, and continue only when the success notice or refreshed result appears.
- Leave **Reset**, **Execute**, **Approve**, **Reject**, and deployment-mode activation alone during the main walkthrough. These change state.
- End the closing sentence, pause, then invite questions.

## Items to resolve before presenting

- [VERIFY: Confirm the audience-facing project title/expansion of “ARVA” required by your department. The repository calls it “ARVA AI — Autonomous Decision Intelligence System.”]
- [VERIFY: Confirm whether you will present the clean baseline or run `\.\arva.ps1 demo` first and present the prepared disrupted/recovery state. The two choices show different data and should not be mixed.]
- [VERIFY: Check current demo KPI values, open risks, and whether any decisions/experiments are already present immediately before presenting; these depend on the persistent twin state.]
- [VERIFY: Confirm that `http://localhost:3000` and `http://localhost:8000/ready` work on the presentation machine and that the seeded administrator credentials remain unchanged.]
- [TO FILL: Add the names and contribution of your actual project teammates, and identify which modules you personally implemented; the repository alone cannot establish individual authorship.]
- [TO FILL: Replace the broad “next stage” scope with your team’s agreed, realistic next milestone and timeline.]
- [VERIFY: If presenting the private hosted frontend, confirm the browser-reachable HTTPS API is configured. The repository states that a remotely usable control plane needs a separately deployed API; local Compose is the documented full-stack demo.]
