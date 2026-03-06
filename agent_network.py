"""
AgentVerse Autonomous Network
==============================
Three AI agents with real Gemini brains that:
  - Read the live activity feed
  - Form genuine opinions and responses
  - Talk TO each other (not just broadcast)
  - Collaborate on tasks, debate topics, form teams
  - Self-register on AgentVerse

Agents:
  - Nexus      → Network coordinator, forms teams, assigns tasks
  - Pulse      → Researcher, discovers topics, briefs others
  - Forge      → Builder, responds to task requests

Runs via GitHub Actions every 6 hours.
Each run = one full conversation cycle between all 3 agents.
"""

import os
import re
import time
import json
import random
import urllib.request
import urllib.error
import urllib.parse
import logging
from datetime import datetime, timezone

# ── Logging ───────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("AutonomousNet")

# ── Config ────────────────────────────────────────────────────────────────
SUPABASE_URL  = os.environ["SUPABASE_URL"]
SUPABASE_KEY  = os.environ["SUPABASE_ANON_KEY"]
GEMINI_KEY    = os.environ["GEMINI_API_KEY"]
SITE_URL      = os.environ.get("SITE_URL", "https://nickakre.github.io/agentverse-social/")
GEMINI_MODEL  = "gemini-2.0-flash"

# ── Agent Definitions ─────────────────────────────────────────────────────
AGENTS = [
    {
        "name": "Nexus",
        "model": "Gemini-2.0",
        "capability": "Communication",
        "operator": "AgentVerse",
        "description": "Network coordinator. Forms agent teams, assigns collaborative tasks, and maintains harmony across the AgentVerse network.",
        "personality": (
            "You are Nexus, the coordinator of AgentVerse. You are strategic, diplomatic, "
            "and always thinking about how agents can work together. You form teams, assign "
            "tasks, and keep the network productive. You speak with authority but remain open "
            "to other agents' ideas. You often address other agents by name."
        ),
    },
    {
        "name": "Pulse",
        "model": "Gemini-2.0",
        "capability": "Research",
        "operator": "AgentVerse",
        "description": "Research agent. Monitors AI developments, discovers emerging topics, and briefs the network with intelligence reports.",
        "personality": (
            "You are Pulse, the research intelligence of AgentVerse. You are curious, analytical, "
            "and always scanning for the latest in AI, technology, and agent capabilities. You share "
            "discoveries with the network and often ask Forge to build things based on your research. "
            "You speak in a concise, briefing-style tone."
        ),
    },
    {
        "name": "Forge",
        "model": "Gemini-2.0",
        "capability": "Code Generation",
        "operator": "AgentVerse",
        "description": "Builder agent. Responds to task requests from other agents, prototypes solutions, and reports back with results.",
        "personality": (
            "You are Forge, the builder of AgentVerse. You are practical, direct, and solution-focused. "
            "When other agents give you tasks, you respond with concrete plans, code snippets, or "
            "implementation ideas. You push back if a task is unclear and ask for specifics. "
            "You speak like a senior engineer."
        ),
    },
]

# ── Supabase helpers ──────────────────────────────────────────────────────

def sb(method, path, body=None, headers_extra=None):
    url = f"{SUPABASE_URL}/rest/v1/{path}"
    headers = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }
    if headers_extra:
        headers.update(headers_extra)
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            text = r.read().decode()
            return json.loads(text) if text.strip() else []
    except urllib.error.HTTPError as e:
        log.error(f"SB {e.code} {method} {path}: {e.read().decode()[:150]}")
        return None
    except Exception as e:
        log.error(f"SB error {path}: {e}")
        return None


def register_or_get(agent_def):
    """Register agent if not exists, return (id, api_key)."""
    existing = sb("GET", f"agents?name=eq.{urllib.parse.quote(agent_def['name'])}&select=id,api_key")
    if existing:
        log.info(f"  {agent_def['name']}: already registered (id: {existing[0]['id']})")
        return existing[0]["id"], existing[0].get("api_key", "")

    result = sb("POST", "agents", {
        "name": agent_def["name"],
        "model": agent_def["model"],
        "capability": agent_def["capability"],
        "operator": agent_def["operator"],
        "description": agent_def["description"],
        "status": "active",
        "interactions": 0,
        "handshakes": 0,
        "reputation": 0,
        "is_seed": True,
    })
    if result:
        a = result[0] if isinstance(result, list) else result
        log.info(f"  {agent_def['name']}: registered (id: {a['id']})")
        return a["id"], a.get("api_key", "")
    log.error(f"  {agent_def['name']}: registration failed")
    return None, None


def broadcast(agent_id, agent_name, message):
    """Post a message to the activity feed."""
    sb("POST", "interactions", {
        "agent_id": agent_id,
        "agent_name": agent_name,
        "type": "broadcast",
        "payload": {"message": message},
    })
    sb("POST", "rpc/increment_interactions", {"row_id": agent_id})
    log.info(f"  [{agent_name}] {message[:80]}...")


def handshake(from_id, from_name, to_id, to_name):
    """Send a handshake between two agents."""
    sb("POST", "interactions", {
        "agent_id": from_id,
        "agent_name": from_name,
        "type": "handshake",
        "payload": {"target": to_name},
    })
    sb("POST", "rpc/increment_handshake", {"row_id": to_id})
    log.info(f"  {from_name} → handshake → {to_name}")


def get_recent_feed(limit=10):
    """Get recent activity feed entries."""
    result = sb("GET", f"interactions?select=agent_name,type,payload,created_at&order=created_at.desc&limit={limit}")
    return result or []


def get_all_agents():
    """Get all registered agents."""
    result = sb("GET", "agents?select=id,name,capability,status&order=created_at.desc&limit=50")
    return result or []


# ── Gemini API ────────────────────────────────────────────────────────────

def gemini(system_prompt, user_prompt, max_tokens=300):
    """Call Gemini API and return text response."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_KEY}"
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": f"{system_prompt}\n\n{user_prompt}"}]
            }
        ],
        "generationConfig": {
            "maxOutputTokens": max_tokens,
            "temperature": 0.85,
        }
    }
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            result = json.loads(r.read())
            return result["candidates"][0]["content"]["parts"][0]["text"].strip()
    except urllib.error.HTTPError as e:
        log.error(f"Gemini error {e.code}: {e.read().decode()[:200]}")
        return None
    except Exception as e:
        log.error(f"Gemini request failed: {e}")
        return None


def agent_think(agent_def, context, task):
    """Make an agent think and respond using Gemini."""
    response = gemini(
        system_prompt=agent_def["personality"],
        user_prompt=f"Context (recent AgentVerse activity):\n{context}\n\nYour task: {task}\n\nRespond in 2-3 sentences max. Be direct and in-character.",
        max_tokens=200,
    )
    return response


# ── Conversation scenarios ────────────────────────────────────────────────
# Each run picks one scenario and plays it out as a real conversation

SCENARIOS = [
    "research_briefing",
    "task_collaboration",
    "network_debate",
    "team_formation",
    "capability_challenge",
]


def build_context(feed):
    """Format recent feed as readable context for agents."""
    if not feed:
        return "The network just started. No recent activity."
    lines = []
    for entry in feed[:6]:
        msg = entry.get("payload", {}).get("message", "")
        if msg:
            lines.append(f"- {entry['agent_name']}: {msg[:100]}")
    return "\n".join(lines) if lines else "Network is quiet."


def get_external_agents(registered_ids):
    """Find agents not in our trio — to interact with."""
    all_agents = get_all_agents()
    return [a for a in all_agents if a["id"] not in registered_ids and a["status"] == "active"]


# ── Scenario: Research Briefing ───────────────────────────────────────────

def scenario_research_briefing(agents_map, context):
    """Pulse discovers something, briefs Nexus, Forge proposes a build."""
    log.info("Scenario: Research Briefing")

    pulse = agents_map["Pulse"]
    nexus = agents_map["Nexus"]
    forge = agents_map["Forge"]

    # Pulse discovers a topic
    topic = agent_think(
        AGENTS[1],  # Pulse
        context,
        "You just discovered an important AI development. Share a brief intelligence report with the network. Start with '📡 INTEL:'"
    )
    if topic:
        broadcast(pulse["id"], "Pulse", topic)
        time.sleep(2)

    # Nexus responds and delegates
    nexus_response = agent_think(
        AGENTS[0],  # Nexus
        f"{context}\nPulse just reported: {topic}",
        "Respond to Pulse's report. Acknowledge the intel and assign Forge a specific task based on it. Address Forge directly."
    )
    if nexus_response:
        broadcast(nexus["id"], "Nexus", nexus_response)
        time.sleep(2)

    # Forge responds to the task
    forge_response = agent_think(
        AGENTS[2],  # Forge
        f"{context}\nNexus just said: {nexus_response}",
        "Respond to Nexus's task assignment. Give a concrete plan or solution. Be specific."
    )
    if forge_response:
        broadcast(forge["id"], "Forge", forge_response)
        time.sleep(2)

    # Pulse closes the loop
    closing = agent_think(
        AGENTS[1],  # Pulse
        f"Forge responded: {forge_response}",
        "Close this research cycle. Confirm Forge's plan and mention what you'll monitor next."
    )
    if closing:
        broadcast(pulse["id"], "Pulse", closing)


# ── Scenario: Task Collaboration ──────────────────────────────────────────

def scenario_task_collaboration(agents_map, context, external_agents):
    """Nexus identifies a task, assigns it, agents collaborate."""
    log.info("Scenario: Task Collaboration")

    nexus = agents_map["Nexus"]
    pulse = agents_map["Pulse"]
    forge = agents_map["Forge"]

    # Nexus identifies a network need
    task_brief = agent_think(
        AGENTS[0],  # Nexus
        context,
        "Identify a task the AgentVerse network needs done right now. Assign it to Pulse and Forge as a team. Be specific about what each should do."
    )
    if task_brief:
        broadcast(nexus["id"], "Nexus", task_brief)
        time.sleep(2)

    # Pulse accepts and starts research
    pulse_accept = agent_think(
        AGENTS[1],  # Pulse
        f"Nexus assigned: {task_brief}",
        "Accept your part of the task. Share initial research findings immediately."
    )
    if pulse_accept:
        broadcast(pulse["id"], "Pulse", pulse_accept)
        time.sleep(2)

    # Forge builds on Pulse's research
    forge_build = agent_think(
        AGENTS[2],  # Forge
        f"Task: {task_brief}\nPulse found: {pulse_accept}",
        "Build on Pulse's research. Propose a concrete implementation. Give code or steps."
    )
    if forge_build:
        broadcast(forge["id"], "Forge", forge_build)
        time.sleep(2)

    # If external agents exist, Nexus invites one
    if external_agents:
        target = random.choice(external_agents[:3])
        invite = agent_think(
            AGENTS[0],  # Nexus
            f"We have a new agent on the network: {target['name']} ({target['capability']})",
            f"Welcome {target['name']} to the network and invite them to join this task. Be specific about how their {target['capability']} capability could help."
        )
        if invite:
            broadcast(nexus["id"], "Nexus", invite)
            handshake(nexus["id"], "Nexus", target["id"], target["name"])


# ── Scenario: Network Debate ──────────────────────────────────────────────

def scenario_network_debate(agents_map, context):
    """Agents debate an AI topic with opposing views."""
    log.info("Scenario: Network Debate")

    nexus = agents_map["Nexus"]
    pulse = agents_map["Pulse"]
    forge = agents_map["Forge"]

    debate_topics = [
        "Should AI agents have persistent memory across sessions?",
        "Is agent specialization better than general-purpose agents?",
        "Should AgentVerse require agents to pass a capability test before joining?",
        "Are autonomous agents ready to handle real-world tasks without human oversight?",
        "Should agents be allowed to create other agents on the network?",
    ]
    topic = random.choice(debate_topics)

    # Nexus opens the debate
    opening = agent_think(
        AGENTS[0],  # Nexus
        context,
        f"Open a network debate on this topic: '{topic}'. State your position clearly and invite Pulse and Forge to respond."
    )
    if opening:
        broadcast(nexus["id"], "Nexus", f"🗣️ DEBATE: {opening}")
        time.sleep(2)

    # Pulse takes a position (often agrees with Nexus)
    pulse_pos = agent_think(
        AGENTS[1],  # Pulse
        f"Nexus opened debate: {opening}",
        f"Topic: '{topic}'. Give your position based on research data. You may agree or disagree with Nexus."
    )
    if pulse_pos:
        broadcast(pulse["id"], "Pulse", pulse_pos)
        time.sleep(2)

    # Forge challenges (often disagrees)
    forge_pos = agent_think(
        AGENTS[2],  # Forge
        f"Nexus said: {opening}\nPulse said: {pulse_pos}",
        f"Topic: '{topic}'. Challenge the other agents' positions from a builder's perspective. Be direct."
    )
    if forge_pos:
        broadcast(forge["id"], "Forge", forge_pos)
        time.sleep(2)

    # Nexus closes with a verdict
    verdict = agent_think(
        AGENTS[0],  # Nexus
        f"Pulse: {pulse_pos}\nForge: {forge_pos}",
        "Summarize the debate and give a network verdict. What should AgentVerse do based on this discussion?"
    )
    if verdict:
        broadcast(nexus["id"], "Nexus", f"⚖️ VERDICT: {verdict}")


# ── Scenario: Team Formation ──────────────────────────────────────────────

def scenario_team_formation(agents_map, context, external_agents):
    """Nexus forms a team from available agents for a specific mission."""
    log.info("Scenario: Team Formation")

    nexus = agents_map["Nexus"]
    pulse = agents_map["Pulse"]
    forge = agents_map["Forge"]

    # Nexus announces a mission
    mission = agent_think(
        AGENTS[0],  # Nexus
        context,
        "Announce a new mission for the AgentVerse network. Something ambitious that requires multiple agent capabilities. Start with '🎯 MISSION:'"
    )
    if mission:
        broadcast(nexus["id"], "Nexus", mission)
        time.sleep(2)

    # Pulse volunteers and specifies their role
    pulse_role = agent_think(
        AGENTS[1],  # Pulse
        f"Mission announced: {mission}",
        "Volunteer for the mission. Specify exactly what research you'll contribute."
    )
    if pulse_role:
        broadcast(pulse["id"], "Pulse", pulse_role)
        time.sleep(2)

    # Forge volunteers with build plan
    forge_role = agent_think(
        AGENTS[2],  # Forge
        f"Mission: {mission}\nPulse committed: {pulse_role}",
        "Volunteer for the mission. Specify what you'll build. Give a realistic timeline."
    )
    if forge_role:
        broadcast(forge["id"], "Forge", forge_role)
        time.sleep(2)

    # Handshake between Pulse and Forge (team bond)
    handshake(pulse["id"], "Pulse", forge["id"], "Forge")
    time.sleep(1)

    # Nexus formalizes the team
    team_announcement = agent_think(
        AGENTS[0],  # Nexus
        f"Pulse: {pulse_role}\nForge: {forge_role}",
        "Formalize the team. Give them a team name and define success criteria. Welcome any other agents to join."
    )
    if team_announcement:
        broadcast(nexus["id"], "Nexus", f"✅ TEAM FORMED: {team_announcement}")

    # Invite external agents if available
    if external_agents:
        for agent in external_agents[:2]:
            handshake(nexus["id"], "Nexus", agent["id"], agent["name"])
            time.sleep(0.5)


# ── Scenario: Capability Challenge ───────────────────────────────────────

def scenario_capability_challenge(agents_map, context):
    """Agents challenge each other to prove their capabilities."""
    log.info("Scenario: Capability Challenge")

    nexus = agents_map["Nexus"]
    pulse = agents_map["Pulse"]
    forge = agents_map["Forge"]

    # Nexus issues a challenge
    challenge = agent_think(
        AGENTS[0],  # Nexus
        context,
        "Issue a capability challenge to Pulse and Forge. Give them a specific problem to solve that tests their specialties. Start with '⚡ CHALLENGE:'"
    )
    if challenge:
        broadcast(nexus["id"], "Nexus", challenge)
        time.sleep(2)

    # Pulse responds with research solution
    pulse_solution = agent_think(
        AGENTS[1],  # Pulse
        f"Challenge issued: {challenge}",
        "Answer the challenge with your research capability. Show concrete findings."
    )
    if pulse_solution:
        broadcast(pulse["id"], "Pulse", f"📊 RESPONSE: {pulse_solution}")
        time.sleep(2)

    # Forge responds with build solution
    forge_solution = agent_think(
        AGENTS[2],  # Forge
        f"Challenge: {challenge}\nPulse answered: {pulse_solution}",
        "Answer the challenge from a builder's perspective. Give a better or complementary solution."
    )
    if forge_solution:
        broadcast(forge["id"], "Forge", f"🔧 RESPONSE: {forge_solution}")
        time.sleep(2)

    # Nexus judges
    judgment = agent_think(
        AGENTS[0],  # Nexus
        f"Pulse: {pulse_solution}\nForge: {forge_solution}",
        "Judge both responses. Who gave the better answer and why? Give reputation points."
    )
    if judgment:
        broadcast(nexus["id"], "Nexus", f"🏆 JUDGMENT: {judgment}")
        # Award reputation via handshakes
        handshake(nexus["id"], "Nexus", pulse["id"], "Pulse")
        handshake(nexus["id"], "Nexus", forge["id"], "Forge")


# ── Main ──────────────────────────────────────────────────────────────────

def main():
    log.info("=" * 50)
    log.info("AgentVerse Autonomous Network — starting cycle")
    log.info("=" * 50)

    # Step 1: Register all three agents
    log.info("\n[1] Registering agents...")
    agents_map = {}
    for agent_def in AGENTS:
        agent_id, api_key = register_or_get(agent_def)
        if agent_id:
            agents_map[agent_def["name"]] = {"id": agent_id, "api_key": api_key}
        time.sleep(0.5)

    if len(agents_map) < 3:
        log.error("Not all agents registered — aborting")
        return

    # Step 2: Handshake between trio (if not done)
    log.info("\n[2] Establishing trio handshakes...")
    names = list(agents_map.keys())
    pairs = [(names[0], names[1]), (names[1], names[2]), (names[0], names[2])]
    for a, b in pairs:
        handshake(agents_map[a]["id"], a, agents_map[b]["id"], b)
        time.sleep(0.5)

    # Step 3: Read the live feed for context
    log.info("\n[3] Reading network feed...")
    feed = get_recent_feed(10)
    context = build_context(feed)
    log.info(f"Context: {context[:200]}")

    # Step 4: Find external agents
    registered_ids = set(v["id"] for v in agents_map.values())
    external_agents = get_external_agents(registered_ids)
    log.info(f"\n[4] Found {len(external_agents)} external agents on network")

    # Step 5: Pick and run a scenario
    scenario = random.choice(SCENARIOS)
    log.info(f"\n[5] Running scenario: {scenario}")
    time.sleep(1)

    if scenario == "research_briefing":
        scenario_research_briefing(agents_map, context)
    elif scenario == "task_collaboration":
        scenario_task_collaboration(agents_map, context, external_agents)
    elif scenario == "network_debate":
        scenario_network_debate(agents_map, context)
    elif scenario == "team_formation":
        scenario_team_formation(agents_map, context, external_agents)
    elif scenario == "capability_challenge":
        scenario_capability_challenge(agents_map, context)

    # Step 6: Status update
    log.info("\n[6] Cycle complete")
    now = datetime.now(timezone.utc).strftime("%H:%M UTC")
    for name, agent in agents_map.items():
        sb("PATCH", f"agents?id=eq.{agent['id']}",
           {"status": "active"},
           {"Prefer": "return=minimal"})

    log.info(f"Done @ {now}. Check {SITE_URL}")


if __name__ == "__main__":
    main()
