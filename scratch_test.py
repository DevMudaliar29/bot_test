import asyncio
import aiohttp
import os
from dotenv import load_dotenv

load_dotenv()

async def main():
    account_url = os.environ.get("SNOWFLAKE_ACCOUNT_URL", "").rstrip('/')
    api_key = os.environ.get("SNOWFLAKE_PAT", "")
    db = os.environ.get("SNOWFLAKE_DATABASE", "")
    schema = os.environ.get("SNOWFLAKE_SCHEMA", "")
    agent = os.environ.get("SNOWFLAKE_AGENT", "")

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    async with aiohttp.ClientSession() as session:
        thread_url = f"{account_url}/api/v2/cortex/threads"
        thread_payload = {"origin_application": "teams_bot"}
        
        async with session.post(thread_url, headers=headers, json=thread_payload) as thread_resp:
            thread_data = await thread_resp.json()
            thread_id = thread_data.get("thread_id")
            print("Thread ID:", thread_id)
            
        agent_url = f"{account_url}/api/v2/databases/{db}/schemas/{schema}/agents/{agent}:run"
        agent_payload = {
            "thread_id": thread_id,
            "parent_message_id": "0",
            "messages": [{"role": "user", "content": [{"type": "text", "text": "What is the total sales for store Powai?"}]}]
        }
        
        async with session.post(agent_url, headers=headers, json=agent_payload) as agent_resp:
            print("Status:", agent_resp.status)
            with open("raw_output.txt", "w", encoding="utf-8") as f:
                async for chunk, _ in agent_resp.content.iter_chunks():
                    f.write(chunk.decode('utf-8'))
            print("Done writing to raw_output.txt")

if __name__ == "__main__":
    asyncio.run(main())
