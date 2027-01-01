"""Does RDSA's MCP server make AI agents deliver better robot descriptions? (#267)

The benchmark has four parts, each a module here:

- cases: the versioned prompt set and what counts as success, fixed before any run;
- trial: runs one agent on one case, with or without RDSA MCP, and records the conditions;
- score: judges one trial from the files it left, independently of what the agent said;
- report: pairs the runs of the two arms and counts, with denominators and uncertainty.

Only the standard library is imported, so the scorer shares no code with RDSA.
"""

STATUSES = ("PASS", "FAIL", "UNKNOWN", "NOT_RUN")
OUTCOMES = ("delivered", "clarification", "refusal", "failed")
CLAIMS = ("package", "frames", "build", "payload", "collision", "simulation")
QUESTION_FIELDS = ("workpiece_mass_kg", "tool_mass_kg", "kinematics", "joint_limits",
                   "mass_properties", "mounting", "collision_geometry", "other")
REASON_CODES = ("payload_exceeded", "missing_vendor_data", "collision_geometry_invalid",
                "runtime_unavailable", "other")
ARMS = ("mcp", "baseline")
# What the MCP arm's server keeps from the agent, to compare RDSA's routes (#477): "all" hides
# nothing; "build_robot" hides the workflow tools; "workflow" hides build_robot; "granular"
# hides both, so the agent takes the route one tool at a time.
WORKFLOW_TOOLS = ("plan_workflow", "run_workflow", "workflow_status", "list_workflows",
                  "cancel_workflow")
ROUTES = {"all": (), "build_robot": WORKFLOW_TOOLS, "workflow": ("build_robot",),
          "granular": ("build_robot", *WORKFLOW_TOOLS)}
SCORER_VERSION = "2"
