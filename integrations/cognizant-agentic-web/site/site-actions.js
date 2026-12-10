// Registers the NEXUS gateway's operations as site actions for the agentic-web runtime.
// agent-manifest.json loads this module through "actions.module". Only the names in
// "actions.agentTools" become model tools, called website_<name>.
//
// The bundle is served by the NEXUS gateway itself (same origin, /agentic/), so these
// calls go to the node's own /api and use the same optional API token as the dashboard
// (localStorage "nexus.token"). No action approves, dispatches or cancels an assignment:
// that remains a human decision in the NEXUS dashboard.

const CATEGORIES = [
  "flooding", "blocked_road", "stranded_people", "medical", "fire", "structural_damage",
  "power_outage", "shelter_need", "supply_need", "missing_person_report", "other",
];

class NexusApi {
  static async call(path, body) {
    const token = localStorage.getItem("nexus.token") || "";
    const headers = { "Content-Type": "application/json" };
    if (token) headers.Authorization = "Bearer " + token;
    const res = await fetch(new URL(path, location.origin), {
      method: body === undefined ? "GET" : "POST",
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    // 4xx: NEXUS refused before changing anything. Return, do not throw.
    if (res.status >= 400 && res.status < 500) {
      return { ok: false, reason: String(data.detail || res.statusText).slice(0, 300) };
    }
    // 5xx or network failure: outcome unknown, so throw (the runtime reports "unknown").
    if (!res.ok) throw new Error("NEXUS gateway error " + res.status);
    return data;
  }
}

const OBJ = (properties, required = []) => ({ type: "object", additionalProperties: false, properties, required });

class SiteActions {
  static registerActions(actions) {
    for (const def of SiteActions.definitions()) actions.register(def);
  }

  static definitions() {
    return [
      {
        name: "get_overview",
        description: "Read this node's summary: incident counts by status and confidence, resources, peers and pending conflicts. Call it first for any general question.",
        effect: "read",
        inputSchema: OBJ({}),
        execute: () => NexusApi.call("/api/overview"),
      },
      {
        name: "list_incidents",
        description: "List incidents with severity, status, confidence label, independent source count and location. Call before naming any incident.",
        effect: "read",
        inputSchema: OBJ({}),
        execute: async () => {
          const r = await NexusApi.call("/api/incidents");
          return r.ok === false ? r : { incidents: (r.incidents || []).slice(0, 50) };
        },
      },
      {
        name: "get_incident",
        description: "Read one incident in full, with its observations, verification explanation and assignments. Use an incident_id from website_list_incidents.",
        effect: "read",
        inputSchema: OBJ({ incident_id: { type: "string", minLength: 1, maxLength: 64 } }, ["incident_id"]),
        execute: ({ incident_id }) => NexusApi.call("/api/incidents/" + encodeURIComponent(incident_id)),
      },
      {
        name: "get_recommendations",
        description: "Compute provisional resource recommendations with rationale, alternatives and warnings. They are suggestions for a coordinator, not dispatches.",
        effect: "read",
        inputSchema: OBJ({ algorithm: { type: "string", enum: ["mincost", "greedy"] } }),
        execute: ({ algorithm }) => NexusApi.call("/api/recommendations?algorithm=" + encodeURIComponent(algorithm || "mincost")),
      },
      {
        name: "plan_route",
        description: "Route between two coordinates on the offline road map, avoiding segments reported blocked or flooded. The result is never a safety guarantee; repeat its warnings.",
        effect: "read",
        inputSchema: OBJ({
          from_lat: { type: "number", minimum: -90, maximum: 90 }, from_lon: { type: "number", minimum: -180, maximum: 180 },
          to_lat: { type: "number", minimum: -90, maximum: 90 }, to_lon: { type: "number", minimum: -180, maximum: 180 },
          mode: { type: "string", enum: ["walk", "vehicle", "boat"] },
        }, ["from_lat", "from_lon", "to_lat", "to_lon"]),
        execute: (a) => NexusApi.call("/api/agents/routing/route", { mode: "vehicle", ...a }),
      },
      {
        name: "get_sync_status",
        description: "Read this node's mesh sync state: connected peers, events behind, and state digest.",
        effect: "read",
        inputSchema: OBJ({}),
        execute: () => NexusApi.call("/api/sync"),
      },
      {
        name: "submit_report",
        description: "Sign and send a new incident report from this node. Use only values the user gave. Once sent it cannot be unsent, so the browser asks the user first. Returns the event_id.",
        effect: "irreversible",
        inputSchema: OBJ({
          category: { type: "string", enum: CATEGORIES },
          title: { type: "string", minLength: 1, maxLength: 120 },
          description: { type: "string", maxLength: 2000 },
          lat: { type: "number", minimum: -90, maximum: 90 },
          lon: { type: "number", minimum: -180, maximum: 180 },
          severity: { type: "integer", minimum: 1, maximum: 5 },
          people_affected: { type: "integer", minimum: 0, maximum: 100000 },
        }, ["category", "title", "lat", "lon", "severity"]),
        // synthetic stays true unless an operator changes it: this assistant is a demo channel.
        execute: (a) => NexusApi.call("/api/reports", { ...a, location_source: "manual", synthetic: true }),
      },
      {
        name: "propose_assignment",
        description: "Publish one current recommendation (incident_id and resource_id from website_get_recommendations) as a proposal for a coordinator to approve. This is not a dispatch. The browser asks the user first.",
        effect: "irreversible",
        inputSchema: OBJ({
          incident_id: { type: "string", minLength: 1, maxLength: 64 },
          resource_id: { type: "string", minLength: 1, maxLength: 64 },
        }, ["incident_id", "resource_id"]),
        execute: (a) => NexusApi.call("/api/agents/coordination/propose", a),
      },
    ];
  }
}

export default SiteActions;
export const registerActions = SiteActions.registerActions;
