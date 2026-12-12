
from psycopg_pool import AsyncConnectionPool
from app.utilis.postgress_sql_retry import retry_postgres

async def initialize_episodic_schema_once(db_pool: AsyncConnectionPool) -> None:
    """Initialize AEP episodic memory schema if it does not exist."""

    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:

            # 1. Enable pgvector
            await cur.execute("CREATE EXTENSION IF NOT EXISTS vector")

            # 2. Store completed execution history and embeddings
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS episodic_memory_embeddings (
                    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
                    user_id TEXT NOT NULL,
                    execution_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    user_request TEXT,
                    agent TEXT,
                    messages JSONB,
                    artifacts_id JSONB,
                    created_at TIMESTAMP(0) NOT NULL DEFAULT NOW(),
                    embedding VECTOR(1536),
                    CONSTRAINT unique_execution_id UNIQUE (execution_id)
                )
            """)

            # 3. Store executions that are still in progress
            await cur.execute("""
                CREATE TABLE IF NOT EXISTS episodic_execution_in_progress (
                    execution_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    user_request TEXT,
                    messages JSONB NOT NULL DEFAULT '[]'::jsonb,
                    updated_at TIMESTAMP(0) NOT NULL DEFAULT NOW()
                )
            """)

            # 4. Add message_ids column for duplicate message protection
            await cur.execute("""
                ALTER TABLE episodic_execution_in_progress
                ADD COLUMN IF NOT EXISTS message_ids JSONB NOT NULL DEFAULT '[]'::jsonb
            """)

            # 5. Vector similarity index
            await cur.execute("""
                CREATE INDEX IF NOT EXISTS episodic_memory_embedding_idx
                ON episodic_memory_embeddings
                USING hnsw (embedding vector_cosine_ops)
            """)

            # 6. User lookup index
            await cur.execute("""
                CREATE INDEX IF NOT EXISTS episodic_memory_user_id_idx
                ON episodic_memory_embeddings (user_id)
            """)

        #await conn.commit() # because your pool uses autocommit=True, the explicit conn.commit() is unnecessary.

async def initialize_episodic_schema(db_pool: AsyncConnectionPool)-> None:
    await retry_postgres(operation = lambda: initialize_episodic_schema_once(db_pool), operation_name="Initialize episodic memory schema")