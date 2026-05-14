import json

with open("raw_output.txt", "r", encoding="utf-8") as f:
    raw_text = f.read()

final_answer = ""
for line in raw_text.splitlines():
    if line.startswith("data:"):
        chunk_str = line[5:].strip()
        if not chunk_str or chunk_str == "[DONE]": 
            continue
        try:
            chunk = json.loads(chunk_str)
            msg_obj = chunk.get("message", chunk) if isinstance(chunk, dict) else {}
            
            if msg_obj.get("role") == "assistant" and "content" in msg_obj:
                for c in msg_obj["content"]:
                    if isinstance(c, dict) and c.get("type") == "text":
                        text_val = c.get("text", "")
                        if len(text_val) > len(final_answer):
                            final_answer = text_val
        except Exception as e:
            pass

print("FINAL ANSWER:")
print(repr(final_answer))
