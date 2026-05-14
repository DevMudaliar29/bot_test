from enum import verify
from botbuilder.core import ActivityHandler, TurnContext, ConversationState, MessageFactory, CardFactory
from botbuilder.schema import ChannelAccount
import json
import aiohttp
import os

# Import the adaptive card generator
from cards import create_action_card

async def query_snowflake_api(prompt: str, history: list = None) -> str:
    account_url = os.environ.get("SNOWFLAKE_ACCOUNT_URL", "").rstrip('/')
    api_key = os.environ.get("SNOWFLAKE_PAT", "")
    db = os.environ.get("SNOWFLAKE_DATABASE", "")
    schema = os.environ.get("SNOWFLAKE_SCHEMA", "")
    agent = os.environ.get("SNOWFLAKE_AGENT", "")
    role = os.environ.get("SNOWFLAKE_ROLE", "")
    
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    
    if role:
        headers["X-Snowflake-Role"] = role
        

    try:
        timeout = aiohttp.ClientTimeout(total=120)
        connector = aiohttp.TCPConnector(ssl=False)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
            # Step 1: Create thread
            thread_url = f"{account_url}/api/v2/cortex/threads"
            thread_payload = {"origin_application": "teams_bot"}
            
            async with session.post(thread_url, headers=headers, json=thread_payload) as thread_resp:
                if thread_resp.status != 200:
                    error_text = await thread_resp.text()
                    return f"Error creating Snowflake thread: {thread_resp.status} - {error_text}"
                
                thread_data = await thread_resp.json()
                thread_id = thread_data.get("thread_id")
                
            if not thread_id:
                return "Error: Snowflake did not return a thread_id."
                
            # Step 2: Run agent
            agent_url = f"{account_url}/api/v2/databases/{db}/schemas/{schema}/agents/{agent}:run"
            
            # The API strictly expects exactly one 'user' message per request.
            # Since the thread is created fresh each time, chat history is already injected into the prompt string.
            messages = []

            # Append the current user prompt
            messages.append({
                "role": "user",
                "content": [{"type": "text", "text": prompt}]
            })
            
            agent_payload = {
                "thread_id": thread_id,
                "parent_message_id": "0",
                "messages": messages
            }
            
            async with session.post(agent_url, headers=headers, json=agent_payload) as agent_resp:
                if agent_resp.status == 200:
                    raw_text = await agent_resp.text()
                    
                    try:
                        # Try to parse as normal JSON if possible (if streaming was disabled)
                        data = json.loads(raw_text)
                        if "messages" in data and len(data["messages"]) > 0:
                            last_msg = data["messages"][-1]
                            return last_msg.get("content", [{}])[0].get("text", str(data))
                        return data.get("response", data.get("text", str(data)))
                    except json.JSONDecodeError:
                        # It is an SSE (Server-Sent Events) stream
                        final_answer = ""
                        for line in raw_text.splitlines():
                            if line.startswith("data:"):
                                chunk_str = line[5:].strip()
                                if not chunk_str or chunk_str == "[DONE]": 
                                    continue
                                try:
                                    chunk = json.loads(chunk_str)
                                    
                                    # Snowflake's final answer is typically under "message" with role "assistant"
                                    # In Cortex V2 schema, it might be at the root with "role": "assistant"
                                    msg_obj = chunk.get("message", chunk) if isinstance(chunk, dict) else {}
                                    
                                    if msg_obj.get("role") == "assistant" and "content" in msg_obj:
                                        for c in msg_obj["content"]:
                                            if isinstance(c, dict) and c.get("type") == "text":
                                                text_val = c.get("text", "")
                                                # Snowflake sends progressive updates, so we keep the longest one
                                                if len(text_val) > len(final_answer):
                                                    final_answer = text_val
                                except Exception:
                                    pass
                        
                        if final_answer.strip():
                            return final_answer
                            
                        # If extraction failed (e.g., the agent crashed before answering), return more of the raw stream
                        return f"Raw Stream Data (Agent might have crashed): {raw_text[:2000]}"
                else:
                    error_text = await agent_resp.text()
                    return f"Error from Snowflake Agent: {agent_resp.status} - {error_text}"
                    
    except Exception as e:
        return f"Failed to connect to Snowflake API: {str(e)}"

class SnowflakeAIBot(ActivityHandler):
    def __init__(self, conversation_state: ConversationState):
        # We pass conversation_state so the bot can remember things between messages
        self.conversation_state = conversation_state
        self.convo_data_accessor = self.conversation_state.create_property("ConversationData")

    async def on_turn(self, turn_context: TurnContext):
        # This runs at the end of every message turn to save our variables
        await super().on_turn(turn_context)
        await self.conversation_state.save_changes(turn_context)

    async def on_members_added_activity(self, members_added: list[ChannelAccount], turn_context: TurnContext):
        # Greets the user when they first open the chat
        for member in members_added:
            if member.id != turn_context.activity.recipient.id:
                await turn_context.send_activity(
                    "Welcome! Please enter the Chain Name (e.g., DMART) and Store Name (e.g., Powai)."
                )

    async def on_message_activity(self, turn_context: TurnContext):
        # Load the memory for this specific conversation
        convo_data = await self.convo_data_accessor.get(turn_context, dict)
        
        # Initialize default variables if they don't exist yet
        if "step" not in convo_data:
            convo_data["step"] = 0
        if "has_submitted_actions" not in convo_data:
            convo_data["has_submitted_actions"] = False
        if "chat_history" not in convo_data:
            convo_data["chat_history"] = []

        # ==========================================
        # 1. HANDLE ADAPTIVE CARD SUBMISSIONS
        # ==========================================
        if turn_context.activity.value:
            submitted_data = turn_context.activity.value
            selected_action = submitted_data.get("action_point")
            other_text = submitted_data.get("other_action_text", "").strip()
            
            if selected_action:
                # Include optional text details if provided
                action_msg = selected_action
                if other_text:
                    action_msg += f" (Details: {other_text})"
                    
                await turn_context.send_activity(
                    f"✅ Action point '{action_msg}' recorded! Session closed successfully. Have a great day!"
                )
                # Clear the session state
                convo_data.clear()
            else:
                await turn_context.send_activity("⚠️ You submitted the form but didn't select an action. Please select one.")
            return

        # ==========================================
        # 2. HANDLE TEXT MESSAGES
        # ==========================================
        user_text = (turn_context.activity.text or "").strip()
        
        # Validations
        if not user_text:
            await turn_context.send_activity("⚠️ Please type a message.")
            return
            
        if len(user_text) > 1000:
            await turn_context.send_activity("⚠️ Your message is too long. Please keep it under 1000 characters.")
            return
            
        user_text_lower = user_text.lower()
        
        # ==========================================
        # 3. ROUTE TO SNOWFLAKE AI BASED ON STEP
        # ==========================================
        if convo_data["step"] == 0:
            # STEP 0: First input (Chain + Store name)
            
            # Send prompt to Snowflake API
            if convo_data.get("multiple_store_options"):
                if not user_text.isdigit():
                    await turn_context.send_activity("⚠️ Please reply with just the number (e.g., '1') corresponding to your store.")
                    return
                    
                await turn_context.send_activity("Checking with Snowflake AI...")
                prompt = (
                    f"The user was previously given these store options: {convo_data['multiple_store_options']}. "
                    f"The user selected option: '{user_text}'. "
                    "Please identify this specific store and provide the standard Q&A insights for it."
                )
                # Clear the options so it doesn't interfere later
                convo_data["multiple_store_options"] = None
                
            elif convo_data.get("pending_correction"):
                if user_text_lower in ["yes", "y", "yeah", "yep", "sure", "correct"]:
                    # User confirmed the spelling correction
                    corrected_name = convo_data["pending_correction"]
                    await turn_context.send_activity(f"Great! Looking up '{corrected_name}'...")
                    prompt = (
                        f"Identify store based on user input: {corrected_name}. "
                        "Generate the predefined Q&A strictly in the context of the identified store and chain name only. "
                        "If there are multiple stores matching this location, include the exact phrase 'MULTIPLE_STORES_FOUND' and list the options as a numbered list."
                    )
                    convo_data["pending_correction"] = None
                else:
                    # User rejected the correction
                    await turn_context.send_activity("Okay, please type the exact chain and store name again.")
                    convo_data["pending_correction"] = None
                    return
            else:
                await turn_context.send_activity("Checking with Snowflake AI...")
                prompt = (
                    f"Identify store based on user input: {user_text}. "
                    "Generate the predefined Q&A strictly in the context of the identified store and chain name only. "
                    "If there are multiple stores matching this location, include the exact phrase 'MULTIPLE_STORES_FOUND' and list the options as a numbered list. "
                    "If no exact match is found, but you find a closely related store (e.g., typo like 'dmart pawai' instead of 'D Mart Powai'), return the exact phrase 'DID_YOU_MEAN: [Corrected Store Name]'. Do not provide insights yet. "
                    "If no store is found and there are no close matches, include the exact phrase 'STORE_NOT_FOUND'."
                )
                
            ai_response = await query_snowflake_api(prompt)
            
            # API Failure Check
            if ai_response.startswith("Error from Snowflake AI") or ai_response.startswith("Failed to connect"):
                await turn_context.send_activity(f"⚠️ {ai_response}")
                await turn_context.send_activity("Please try again later.")
                return
            
            # Check if the AI failed to find the store
            resp_lower = ai_response.lower()
            not_found_phrases = ["store_not_found", "not found", "cannot find", "could not find", "unable to find", "unable to locate", "doesn't match", "does not exist"]
            multiple_phrases = ["multiple_stores_found", "multiple stores", "which one"]
            
            if "did_you_mean:" in resp_lower:
                # The AI caught a typo and is asking for confirmation
                import re
                match = re.search(r"DID_YOU_MEAN:\s*(.*)", ai_response, re.IGNORECASE)
                corrected_name = match.group(1).strip() if match else ai_response.split(":")[-1].strip()
                
                convo_data["pending_correction"] = corrected_name
                await turn_context.send_activity(f"Hmm, I couldn't find an exact match. Did you mean **{corrected_name}**? (Yes/No)")
                return
                
            if any(phrase in resp_lower for phrase in not_found_phrases):
                # The store wasn't found. Let the user know and keep them in Step 0.
                await turn_context.send_activity(ai_response)
                await turn_context.send_activity("⚠️ Please check your spelling and rewrite the Chain and Store name.")
                return
                
            if any(phrase in resp_lower for phrase in multiple_phrases):
                # Multiple stores found. Let the user clarify and keep them in Step 0.
                convo_data["multiple_store_options"] = ai_response
                await turn_context.send_activity(ai_response)
                await turn_context.send_activity("ℹ️ Please reply with the corresponding number to choose your store.")
                return
            
            # Save to history
            convo_data["chat_history"].append({"role": "user", "content": user_text})
            convo_data["chat_history"].append({"role": "assistant", "content": ai_response})
            
            await turn_context.send_activity(ai_response)
            
            # Ask for follow ups
            await turn_context.send_activity("Do you have any follow up questions? (Yes/No)")
            
            # Update state to indicate we are now in the follow-up phase
            convo_data["step"] = 1
            
        elif convo_data["step"] == 1:
            # STEP 1: Follow-up Questions Phase
            if user_text_lower in ["no", "nope", "none", "nothing", "no thanks", "no."]:
                # User is done with questions, send the action card
                card_attachment = CardFactory.adaptive_card(create_action_card())
                message = MessageFactory.attachment(card_attachment)
                await turn_context.send_activity(message)
                
                # Move to waiting for submission step
                convo_data["step"] = 2
                
            elif user_text_lower in ["yes", "yep", "yeah", "sure", "yes."]:
                await turn_context.send_activity("Please ask your follow up question.")
                
            else:
                # Treat any other text as an actual follow up question
                await turn_context.send_activity("Asking Snowflake AI...")
                
                # Construct prompt with chat history
                history_text = "\n".join([f"{msg['role'].capitalize()}: {msg['content']}" for msg in convo_data["chat_history"]])
                prompt = f"Here is the chat history:\n{history_text}\n\nAnswer this follow up question from the user: {user_text}"
                
                ai_response = await query_snowflake_api(prompt, convo_data["chat_history"])
                
                # API Failure Check
                if ai_response.startswith("Error from Snowflake AI") or ai_response.startswith("Failed to connect"):
                    await turn_context.send_activity(f"⚠️ {ai_response}")
                    await turn_context.send_activity("Please try again later.")
                    return
                
                # Save to history
                convo_data["chat_history"].append({"role": "user", "content": user_text})
                convo_data["chat_history"].append({"role": "assistant", "content": ai_response})
                
                await turn_context.send_activity(ai_response)
                await turn_context.send_activity("Do you have any more follow up questions? (Yes/No)")
                
        elif convo_data["step"] == 2:
            # STEP 2: Waiting for Action Card submission
            await turn_context.send_activity("🛑 Please select an action from the card above and click Submit to close the session.")
