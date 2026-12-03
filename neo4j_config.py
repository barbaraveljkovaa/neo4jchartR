"""
Neo4j connection config for instance BarbaraTest.
Connects to the default database "neo4j" on that instance.
Set NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD in environment or .env file.
"""
import os

# Optional: load .env file if python-dotenv is installed
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

NEO4J_URI = os.getenv("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "")
NEO4J_DATABASE = os.getenv("NEO4J_DATABASE", "neo4j")

# When true, read APIs use in-memory data (demo_graph_store: the MIMIC-IV demo patients by default)
# and never open the Neo4j driver.
# USE_GRAPH_DEMO=1 forces it on, USE_GRAPH_DEMO=0 forces Neo4j. If USE_GRAPH_DEMO is not set at all
# and no NEO4J_PASSWORD is configured, there is no database to talk to, so demo mode is used.
_demo_env = os.getenv("USE_GRAPH_DEMO")
if _demo_env is None:
    USE_GRAPH_DEMO = not NEO4J_PASSWORD
else:
    USE_GRAPH_DEMO = _demo_env.strip().lower() in ("1", "true", "yes", "on")
