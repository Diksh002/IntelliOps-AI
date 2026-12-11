import os
import sqlite3
import json
import logging

logger = logging.getLogger(__name__)

try:
    from langchain_openai import ChatOpenAI
    from langchain.agents import AgentExecutor, create_react_agent
    from langchain.tools import Tool
    from langchain.prompts import PromptTemplate
    _CUSTOM_AGENT_DEPS_AVAILABLE = True
except ImportError:
    _CUSTOM_AGENT_DEPS_AVAILABLE = False


def _get_db_path() -> str:
    env_path = os.getenv("DATABASE_PATH") or os.getenv("DATASCOUT_DB_PATH") or os.getenv("SQLITE_DB_PATH")
    if env_path:
        return os.path.abspath(env_path)
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidate = os.path.join(base_dir, "datascout.db")
    if os.path.isfile(candidate):
        return candidate
    return os.path.abspath("datascout.db")


def load_custom_agent(agent_id: int):
    """Load a custom agent configuration from database with reliable connection management."""
    timeout = float(os.getenv("SQLITE_TIMEOUT", "30.0"))
    busy_timeout_ms = int(os.getenv("SQLITE_BUSY_TIMEOUT_MS", "30000"))
    conn = sqlite3.connect(_get_db_path(), timeout=timeout)
    conn.execute(f"PRAGMA busy_timeout = {busy_timeout_ms};")
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM custom_agents WHERE id = ?", (agent_id,))
        row = cursor.fetchone()
        if not row:
            return None
        return dict(row)
    finally:
        conn.close()


def execute_custom_agent(agent_config: dict, query: str):
    """Execute a custom agent with the given query"""
    if not _CUSTOM_AGENT_DEPS_AVAILABLE:
        return {
            "success": False,
            "error": "External AI agent libraries (langchain, langchain-openai) are not installed. Please install backend/requirements.txt.",
            "response": "Custom agent execution is unavailable because required packages are not installed in the environment.",
            "agent_name": agent_config.get("name", "Custom Agent")
        }

    api_key = os.getenv("OPENAI_API_KEY")
    
    if not api_key or api_key == "sk-placeholder" or api_key.startswith("your-") or not (api_key.startswith("sk-") or api_key.startswith("sk-proj-")):
        return {
            "success": False,
            "error": "OpenAI API key is not configured. Please add a valid OPENAI_API_KEY to backend/.env.",
            "response": "OpenAI API key is required to execute custom multi-tool agent workflows.",
            "agent_name": agent_config.get("name", "Custom Agent")
        }
    
    try:
        # Parse enabled tools safely
        tools_raw = agent_config.get("tools", "[]")
        if isinstance(tools_raw, list):
            enabled_tools = tools_raw
        elif isinstance(tools_raw, str):
            try:
                enabled_tools = json.loads(tools_raw)
            except Exception:
                enabled_tools = []
        else:
            enabled_tools = []
        
        # Build tools list
        tools = []
        
        if "sql" in enabled_tools:
            from .sql_agent import SQLAgent
            agent_inst = SQLAgent()
            sql_tool = Tool(
                name="SQL_Database",
                func=lambda q: agent_inst.query(q).get("answer", ""),
                description="Useful for querying the financial database. Input should be a natural language question."
            )
            tools.append(sql_tool)
        
        if "rag" in enabled_tools:
            from .rag_agent import rag_agent_node
            rag_tool = Tool(
                name="Document_Search",
                func=lambda q: str(rag_agent_node({"query": q}).get("messages", [""])[0]),
                description="Useful for searching enterprise documents and reports. Input should be a question about documents."
            )
            tools.append(rag_tool)
        
        # Create LLM with custom system prompt
        llm = ChatOpenAI(model="gpt-4o", temperature=0)
        
        # Create agent prompt template
        template = """You are {agent_name}.

{system_prompt}

You have access to the following tools:

{tools}

Tool names: {tool_names}

Use the following format:

Question: the input question you must answer
Thought: you should always think about what to do
Action: the action to take, should be one of [{tool_names}]
Action Input: the input to the action
Observation: the result of the action
... (this Thought/Action/Action Input/Observation can repeat N times)
Thought: I now know the final answer
Final Answer: the final answer to the original input question

Begin!

Question: {input}
Thought: {agent_scratchpad}"""

        prompt = PromptTemplate(
            template=template,
            input_variables=["input", "agent_scratchpad"],
            partial_variables={
                "agent_name": agent_config["name"],
                "system_prompt": agent_config["system_prompt"],
                "tools": "\n".join([f"{tool.name}: {tool.description}" for tool in tools]),
                "tool_names": ", ".join([tool.name for tool in tools])
            }
        )
        
        # Create and run agent
        agent = create_react_agent(llm, tools, prompt)
        agent_executor = AgentExecutor(
            agent=agent, 
            tools=tools, 
            verbose=True,
            handle_parsing_errors=True,
            max_iterations=5
        )
        
        result = agent_executor.invoke({"input": query})
        return {
            "success": True,
            "response": result.get("output", str(result)),
            "agent_name": agent_config["name"]
        }
        
    except Exception as e:
        return {
            "success": False,
            "error": str(e),
            "agent_name": agent_config["name"]
        }
