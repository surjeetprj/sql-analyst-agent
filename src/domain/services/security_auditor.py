import re

class SQLSecurityAuditor:
    FORBIDDEN_KEYWORDS = {"DROP", "TRUNCATE", "DELETE", "ALTER", "GRANT", "REVOKE"}
    WRITE_COMMAND = re.compile(
        r"\b(?:(?:(?:DROP|ALTER|CREATE)\s+(?:TABLE|VIEW|INDEX|SCHEMA|DATABASE)"
        r"|TRUNCATE\s+TABLE|DELETE\s+FROM|INSERT\s+INTO)\b"
        r"|UPDATE\s+[\w.\"]+\s+SET\s+[\w.\"]+\s*=)",
        re.IGNORECASE,
    )

    def allows_request(self, request: str) -> bool:
        """Reject explicit SQL write commands before contacting the model."""
        return self.WRITE_COMMAND.search(request) is None

    def validate_query(self, sql: str) -> bool:
        """Returns True if the query is safe, False otherwise."""
        # Check for destructive keywords
        if any(kw in sql.upper() for kw in self.FORBIDDEN_KEYWORDS):
            return False
        
        # Ensure it's a SELECT query
        if not sql.strip().upper().startswith("SELECT"):
            return False
            
        return True
