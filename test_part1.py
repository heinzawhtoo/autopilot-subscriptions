import asyncio
import sys
from config import DB_PATH, SCHEMA_PATH, OUTLINE_API_URL, OUTLINE_CERT_SHA256
from database.db import Database
from services.outline_api import OutlineClient


async def main() -> None:
    write_test = "--write-test" in sys.argv

    # 1. Test SQLite DB initialization and basic operations
    print("[1/2] Testing SQLite database...")
    db = Database(db_path=DB_PATH, schema_path=SCHEMA_PATH)
    await db.init_db()

    user = await db.create_offline_user(display_name="Test Offline User", username="test_offline")
    new_bal = await db.adjust_balance(
        user_id=user["id"],
        amount_mmk=5000,
        tx_type="admin_adjust",
        description="Part 1 test credit",
    )
    print(f"  DB OK -> Created user ID={user['id']}, Balance={new_bal} MMK")

    # 2. Test Outline Server API connectivity
    print("[2/2] Testing Outline Server API...")
    outline = OutlineClient(api_url=OUTLINE_API_URL, cert_sha256=OUTLINE_CERT_SHA256)
    info = await outline.get_server_info()
    keys = await outline.list_keys()
    metrics = await outline.get_transfer_metrics()
    print(f"  Outline API OK -> Server='{info.get('name')}', Active Keys={len(keys)}, Metrics Entries={len(metrics)}")

    # Optional: test creating, setting limit, and immediately deleting a dummy key
    if write_test:
        print("  Running write test (create -> limit -> delete)...")
        temp_key = await outline.create_key(name="bot_smoke_test", data_limit_gb=1.0)
        key_id = str(temp_key["id"])
        print(f"  Created temp key ID={key_id}")
        try:
            usage = await outline.get_key_usage_gb(key_id)
            print(f"  Verified temp key usage={usage} GB")
        finally:
            await outline.delete_key(key_id)
            print(f"  Cleaned up temp key ID={key_id}")


if __name__ == "__main__":
    asyncio.run(main())
