import unittest

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from database import ChatMessage, Conversation, User, migrate_database


class DatabaseMigrationTests(unittest.TestCase):
    def test_legacy_accounts_and_chat_rows_are_preserved(self):
        engine = create_engine("sqlite:///:memory:")
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    """
                    CREATE TABLE users (
                        id INTEGER PRIMARY KEY,
                        username VARCHAR(50) NOT NULL,
                        email VARCHAR(100) NOT NULL,
                        password VARCHAR(255) NOT NULL
                    )
                    """
                )
                connection.exec_driver_sql(
                    """
                    CREATE TABLE chat_messages (
                        id INTEGER PRIMARY KEY,
                        user_id INTEGER NOT NULL,
                        role VARCHAR(20) NOT NULL,
                        message TEXT,
                        image VARCHAR(255)
                    )
                    """
                )
                connection.exec_driver_sql(
                    "INSERT INTO users (id, username, email, password) VALUES (1, 'legacy', 'legacy@example.test', 'stored-hash')"
                )
                connection.exec_driver_sql(
                    "INSERT INTO chat_messages (id, user_id, role, message) VALUES (1, 1, 'user', 'Old question')"
                )
                connection.exec_driver_sql(
                    "INSERT INTO chat_messages (id, user_id, role, message) VALUES (2, 1, 'model', 'Old answer')"
                )

            migrate_database(engine)
            migrate_database(engine)

            session = sessionmaker(bind=engine)()
            try:
                user = session.get(User, 1)
                self.assertEqual(user.password_hash, "stored-hash")

                conversation = session.query(Conversation).one()
                self.assertEqual(conversation.title, "Old question")
                messages = (
                    session.query(ChatMessage)
                    .order_by(ChatMessage.id)
                    .all()
                )
                self.assertEqual([message.message for message in messages], ["Old question", "Old answer"])
                self.assertTrue(all(message.conversation_id == conversation.id for message in messages))
                self.assertTrue(all(message.timestamp is not None for message in messages))

                columns = {column["name"] for column in inspect(engine).get_columns("chat_messages")}
                self.assertIn("conversation_id", columns)
                self.assertIn("timestamp", columns)
                user_columns = {column["name"] for column in inspect(engine).get_columns("users")}
                self.assertEqual(user_columns, {"id", "username", "password_hash", "created_at"})
                with engine.connect() as connection:
                    self.assertEqual(connection.exec_driver_sql("PRAGMA foreign_key_check").all(), [])
            finally:
                session.close()
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
