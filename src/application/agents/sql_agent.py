import os
import re
from typing import TypedDict
from langgraph.graph import StateGraph, END
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.prompts import ChatPromptTemplate
from langsmith import traceable
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from src.domain.services.security_auditor import SQLSecurityAuditor
from src.infrastructure.config import get_backend_settings
settings = get_backend_settings()
from src.infrastructure.database.session import AsyncSessionFactory

# Inject LangSmith settings into OS environment so LangChain automatically traces
os.environ["LANGCHAIN_TRACING_V2"] = settings.LANGCHAIN_TRACING_V2
os.environ["LANGCHAIN_ENDPOINT"] = settings.LANGCHAIN_ENDPOINT
os.environ["LANGCHAIN_PROJECT"] = settings.LANGCHAIN_PROJECT
if settings.LANGCHAIN_API_KEY:
    os.environ["LANGCHAIN_API_KEY"] = settings.LANGCHAIN_API_KEY


class AgentState(TypedDict):
    user_query: str
    schema_context: str
    generated_sql: str
    is_safe: bool
    error_message: str
    auditor_retries: int
    data: list

llm = ChatGoogleGenerativeAI(
    model=settings.GEMINI_MODEL,
    api_key=settings.GEMINI_API_KEY,
    vertexai=False,
)
auditor = SQLSecurityAuditor()

def request_guard_node(state: AgentState):
    if auditor.allows_request(state["user_query"]):
        return {"is_safe": True}

    return {
        "is_safe": False,
        "error_message": "Only read-only analytics requests are allowed.",
    }

@traceable(name="context_retriever")
def context_retriever_node(state: AgentState):
    print("🧠 [Planner]: Retrieving Semantic Schema...")
    
    try:
        # Dynamically find the project root and locate the real Cube YAML file
        base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))
        yaml_path = os.path.join(base_dir, "cube", "model", "sales.yml")
        
        with open(yaml_path, "r") as f:
            real_cube_schema = f.read()
    except Exception as e:
        print(f"⚠️ [Planner]: Could not read cube YAML: {e}")
        real_cube_schema = "Schema not found."
        
    return {"schema_context": real_cube_schema}

@traceable(name="sql_coder")
def sql_coder_node(state: AgentState):
    print(f"💻 [Coder]: Asking Gemini to write SQL for -> '{state['user_query']}'")
    
    system_prompt = (
        "You are a senior PostgreSQL data analyst. Use the provided schema to write a SQL query. "
        "Use simple, unqualified aliases for tables, for example FROM public.sales AS s. "
        "Return ONLY the raw SQL code. Do not use any markdown formatting. No explanations.\n\n"
        "Schema:\n{schema}"
    )
    
    if state.get("error_message") and state.get("generated_sql"):
        system_prompt += (
            "\n\nThe previous SQL query you generated:\n{generated_sql}\n\n"
            "Failed with this error:\n{error_message}\n\nPlease fix the query."
        )
        
    prompt = ChatPromptTemplate.from_messages([
        ("system", system_prompt),
        ("human", "{query}")
    ])
    
    response = llm.invoke(prompt.format_messages(
        schema=state['schema_context'], 
        query=state['user_query'],
        generated_sql=state.get("generated_sql", ""),
        error_message=state.get("error_message", "")
    ))
    
    sql = response.text.strip()
    fenced_sql = re.fullmatch(r"```(?:sql)?[ \t]*\r?\n(.*?)\r?\n```", sql, re.IGNORECASE | re.DOTALL)
    return {"generated_sql": fenced_sql[1].strip() if fenced_sql else sql}

@traceable(name="security_auditor")
def security_auditor_node(state: AgentState):
    print("🛡️ [Auditor]: Scanning generated SQL for vulnerabilities...")
    sql = state.get("generated_sql", "")
    is_safe = auditor.validate_query(sql)
    
    retries = state.get("auditor_retries", 0)
    
    if not is_safe:
        print("🚨 [Auditor]: MALICIOUS QUERY DETECTED! Blocking execution.")
        # Added extra context so the LLM knows WHY it failed, helping it self-heal
        return {
            "is_safe": False, 
            "error_message": "SQL Injection attempt detected and blocked. Note: You are an Analyst. You must only use SELECT statements. DO NOT use INSERT, UPDATE, DELETE, DROP, etc.", 
            "auditor_retries": retries + 1
        }
    
    print("✅ [Auditor]: Query is safe.")
    return {"is_safe": True, "error_message": "", "auditor_retries": retries}

@traceable(name="database_executor")
async def execute_sql_node(state: AgentState):
    print("🚀 [Executor]: Running SQL against database...")
    sql = state["generated_sql"]
    try:
        async with AsyncSessionFactory() as session:
            result = await session.execute(text(sql))
            rows = result.mappings().all()
            data = [dict(row) for row in rows]
            return {"data": data, "error_message": ""}
    except SQLAlchemyError as e:
        print(f"⚠️ [Executor]: SQL execution failed: {e}")
        retries = state.get("auditor_retries", 0)
        return {"error_message": str(e), "auditor_retries": retries + 1}


workflow = StateGraph(AgentState)

workflow.add_node("request_guard", request_guard_node)
workflow.add_node("retriever", context_retriever_node)
workflow.add_node("coder", sql_coder_node)
workflow.add_node("auditor", security_auditor_node)
workflow.add_node("executor", execute_sql_node)

workflow.set_entry_point("request_guard")
workflow.add_conditional_edges(
    "request_guard",
    lambda state: "retriever" if state["is_safe"] else END,
    ["retriever", END],
)
workflow.add_edge("retriever", "coder")
workflow.add_edge("coder", "auditor")

MAX_RETRIES = 3

def auditor_router(state: AgentState):
    retries = state.get("auditor_retries", 0)

    # Hard stop: SQL injection detected — never self-heal a malicious query
    if not state["is_safe"] and "SQL Injection" in state["error_message"]:
        print(f"🚫 [Router]: SQL Injection blocked. Terminating.")
        return END

    # If the query is safe, route to the Database Executor
    if state["is_safe"]:
        return "executor"

    # Unsafe for another reason — retry up to MAX_RETRIES
    if retries < MAX_RETRIES:
        print(f"🔄 [Router]: Auditor retry {retries}/{MAX_RETRIES}. Sending back to coder.")
        return "coder"

    # Retry limit exceeded — terminate
    print(f"❌ [Router]: Max auditor retries ({MAX_RETRIES}) reached. Terminating.")
    return END

def executor_router(state: AgentState):
    retries = state.get("auditor_retries", 0)

    # DB execution failed — retry up to MAX_RETRIES
    if state.get("error_message"):
        if retries < MAX_RETRIES:
            print(f"🔄 [Router]: Executor retry {retries}/{MAX_RETRIES}. Sending back to coder.")
            return "coder"
        # Retry limit exceeded — terminate
        print(f"❌ [Router]: Max executor retries ({MAX_RETRIES}) reached. Terminating.")
        return END

    # No error — we have our data, finish the graph
    return END

workflow.add_conditional_edges("auditor", auditor_router)
workflow.add_conditional_edges("executor", executor_router)

sql_agent_graph = workflow.compile()
