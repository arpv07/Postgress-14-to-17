
from app.core.database import create_schema_for_development

if __name__ == "__main__":
    create_schema_for_development()
    print("Database tables created successfully.")
