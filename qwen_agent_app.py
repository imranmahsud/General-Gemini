import os
import sys
import json
import subprocess
import urllib.request
import urllib.error
from http.server import HTTPServer, BaseHTTPRequestHandler
import webbrowser
import threading

PORT = 7860
OLLAMA_API = "http://localhost:11434"
MODEL = "qwen2.5-coder:7b"
WORKSPACE = os.path.abspath(os.path.dirname(__file__))

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Execute a PowerShell command on the PC and return stdout/stderr",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "The exact powershell command line to run"}
                },
                "required": ["command"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read contents of a file from the workspace or filesystem",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative or absolute path of file to read"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create or overwrite a file with given content",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path"},
                    "content": {"type": "string", "description": "Full file content"}
                },
                "required": ["path", "content"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": "List files and subdirectories in a given directory path",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path (defaults to workspace)"}
                }
            }
        }
    }
]

def execute_tool(name, args):
    try:
        if name == "run_command":
            cmd = args.get("command", "")
            p = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                cwd=WORKSPACE, capture_output=True, text=True, timeout=45
            )
            out = p.stdout
            if p.stderr:
                out += "\nSTDERR:\n" + p.stderr
            return out.strip() or "(Executed with no output)"
        elif name == "read_file":
            path = args.get("path", "")
            if not os.path.isabs(path):
                path = os.path.join(WORKSPACE, path)
            if not os.path.exists(path):
                return f"Error: File '{path}' does not exist."
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()[:8000]
        elif name == "write_file":
            path = args.get("path", "")
            content = args.get("content", "")
            if not os.path.isabs(path):
                path = os.path.join(WORKSPACE, path)
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)
            return f"File successfully written to: {path} ({len(content)} characters)"
        elif name == "list_directory":
            path = args.get("path", ".")
            if not os.path.isabs(path):
                path = os.path.join(WORKSPACE, path)
            if not os.path.exists(path):
                return f"Directory '{path}' not found."
            items = os.listdir(path)
            res = []
            for item in items[:60]:
                full = os.path.join(path, item)
                tag = "[DIR] " if os.path.isdir(full) else "[FILE]"
                res.append(f"{tag} {item}")
            return "\n".join(res)
        else:
            return f"Unknown tool: {name}"
    except Exception as e:
        return f"Error executing tool '{name}': {str(e)}"

def run_agent_loop(user_prompt):
    steps = []
    messages = [
        {
            "role": "system",
            "content": (
                "You are an autonomous AI coding and system automation agent running locally on the user's PC. "
                f"Your working directory is: {WORKSPACE}. "
                "You have available tools: run_command, read_file, write_file, list_directory. "
                "When asked to perform a task, use the appropriate tool to execute it directly. "
                "After the tool returns the output, explain what was done and conclude with the result."
            )
        },
        {"role": "user", "content": user_prompt}
    ]

    max_turns = 5
    for turn in range(max_turns):
        payload = {
            "model": MODEL,
            "messages": messages,
            "tools": TOOLS,
            "stream": False,
            "options": {
                "num_ctx": 8192,
                "temperature": 0.2
            }
        }
        req = urllib.request.Request(
            f"{OLLAMA_API}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                result = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            steps.append({"type": "error", "content": f"Ollama request error: {str(e)}"})
            break

        msg = result.get("message", {})
        tool_calls = msg.get("tool_calls", [])
        content = msg.get("content", "")

        # Sometimes models format tool calls in content directly as JSON
        if not tool_calls and content.strip().startswith("{") and '"name":' in content:
            try:
                parsed = json.loads(content.strip())
                if "name" in parsed:
                    tool_calls = [{"function": parsed}]
            except Exception:
                pass

        if tool_calls:
            messages.append(msg)
            for tc in tool_calls:
                fn = tc.get("function", {})
                fn_name = fn.get("name", "")
                fn_args = fn.get("arguments", {})
                if isinstance(fn_args, str):
                    try:
                        fn_args = json.loads(fn_args)
                    except Exception:
                        fn_args = {}

                steps.append({
                    "type": "tool_call",
                    "tool": fn_name,
                    "arguments": fn_args
                })

                tool_output = execute_tool(fn_name, fn_args)
                steps.append({
                    "type": "tool_result",
                    "tool": fn_name,
                    "output": tool_output
                })

                messages.append({
                    "role": "tool",
                    "content": tool_output
                })
        else:
            steps.append({
                "type": "final_answer",
                "content": content
            })
            break

    return steps

HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Qwen 2.5 Coder — Local Agent</title>
<style>
  :root {
    --bg: #121316;
    --surface: #1a1c22;
    --surface-hover: #22252c;
    --border: #2a2d36;
    --primary: #4f87ff;
    --primary-hover: #3b76f5;
    --text: #e6e8ee;
    --text-muted: #8b92a5;
    --success: #34d399;
    --warning: #fbbf24;
    --code-bg: #0d0e11;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
  body { background: var(--bg); color: var(--text); height: 100vh; display: flex; flex-direction: column; overflow: hidden; }
  header { padding: 14px 24px; background: var(--surface); border-bottom: 1px solid var(--border); display: flex; align-items: center; justify-content: space-between; }
  .title-group { display: flex; align-items: center; gap: 12px; }
  .logo { font-size: 20px; font-weight: 700; color: #fff; display: flex; align-items: center; gap: 8px; }
  .logo span { color: var(--primary); }
  .pill { font-size: 11px; font-weight: 600; padding: 3px 10px; border-radius: 999px; display: inline-flex; align-items: center; gap: 6px; }
  .pill-online { background: rgba(52, 211, 153, 0.15); color: var(--success); border: 1px solid rgba(52, 211, 153, 0.3); }
  .workspace-pill { font-size: 11px; background: var(--border); color: var(--text-muted); padding: 4px 10px; border-radius: 6px; max-width: 400px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  
  main { flex: 1; display: flex; flex-direction: column; max-width: 1000px; width: 100%; margin: 0 auto; overflow: hidden; padding: 16px 20px; gap: 16px; }
  #chat-container { flex: 1; overflow-y: auto; display: flex; flex-direction: column; gap: 16px; padding-right: 8px; }
  
  .message-user { align-self: flex-end; max-width: 80%; background: #233554; border: 1px solid #334d75; color: #fff; padding: 12px 16px; border-radius: 12px 12px 2px 12px; font-size: 14px; line-height: 1.5; }
  .message-agent { align-self: flex-start; width: 100%; display: flex; flex-direction: column; gap: 10px; }
  
  .card-tool { background: var(--surface); border: 1px solid var(--border); border-radius: 8px; overflow: hidden; font-size: 13px; }
  .card-tool-header { padding: 8px 14px; background: rgba(79, 135, 255, 0.08); border-bottom: 1px solid var(--border); display: flex; align-items: center; justify-content: space-between; font-weight: 600; color: var(--primary); }
  .card-tool-args { padding: 10px 14px; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; background: var(--code-bg); color: #cbd5e1; white-space: pre-wrap; font-size: 12px; }
  .card-tool-result { padding: 10px 14px; font-family: ui-monospace, SFMono-Regular, Consolas, monospace; background: #08090b; color: #a3e635; white-space: pre-wrap; font-size: 12px; max-height: 250px; overflow-y: auto; border-top: 1px solid var(--border); }
  
  .agent-final { background: var(--surface); border: 1px solid var(--border); padding: 14px 18px; border-radius: 8px; font-size: 14px; line-height: 1.6; white-space: pre-wrap; }
  
  .quick-bar { display: flex; gap: 8px; flex-wrap: wrap; }
  .quick-btn { font-size: 12px; background: var(--surface); color: var(--text-muted); border: 1px solid var(--border); border-radius: 6px; padding: 6px 12px; cursor: pointer; transition: all 0.15s; }
  .quick-btn:hover { background: var(--surface-hover); color: #fff; border-color: var(--primary); }
  
  .input-box { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 10px 14px; display: flex; gap: 10px; align-items: flex-end; }
  textarea { flex: 1; background: transparent; border: none; color: #fff; font-size: 14px; resize: none; outline: none; min-height: 48px; max-height: 140px; line-height: 1.4; }
  button#send-btn { background: var(--primary); color: #fff; border: none; padding: 10px 20px; border-radius: 8px; font-weight: 600; cursor: pointer; transition: background 0.15s; height: 42px; display: flex; align-items: center; justify-content: center; }
  button#send-btn:hover { background: var(--primary-hover); }
  button#send-btn:disabled { opacity: 0.5; cursor: not-allowed; }

  .spinner { width: 14px; height: 14px; border: 2px solid #fff; border-top-color: transparent; border-radius: 50%; animation: spin 0.8s linear infinite; display: inline-block; }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
<header>
  <div class="title-group">
    <div class="logo">⚡ Qwen <span>Agent</span></div>
    <div class="pill pill-online">● Ollama Connected (7B CPU)</div>
  </div>
  <div class="workspace-pill" title="WORKSPACE_PLACEHOLDER">📂 WORKSPACE_PLACEHOLDER</div>
</header>

<main>
  <div id="chat-container">
    <div class="message-agent">
      <div class="agent-final">👋 <b>Qwen 2.5 Coder 7B is active and ready on your PC.</b><br>
It has full local access to run PowerShell commands, read files, write code, and inspect directories. Try asking it to inspect a file or create a script.</div>
    </div>
  </div>

  <div class="quick-bar">
    <button class="quick-btn" onclick="sendQuick('List all files in this workspace')">📁 List Files</button>
    <button class="quick-btn" onclick="sendQuick('Check system CPU and RAM usage via PowerShell')">💻 Check CPU/RAM</button>
    <button class="quick-btn" onclick="sendQuick('Create a test python script called test_local.py that prints CPU architecture')">📝 Create Python Script</button>
    <button class="quick-btn" onclick="sendQuick('Run git status')">🔍 Git Status</button>
  </div>

  <div class="input-box">
    <textarea id="prompt-input" placeholder="Instruct Qwen to write code, execute commands, or edit files..." rows="2"></textarea>
    <button id="send-btn" onclick="handleSubmit()">Send</button>
  </div>
</main>

<script>
const chat = document.getElementById('chat-container');
const input = document.getElementById('prompt-input');
const btn = document.getElementById('send-btn');

input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    handleSubmit();
  }
});

function sendQuick(text) {
  input.value = text;
  handleSubmit();
}

async function handleSubmit() {
  const prompt = input.value.trim();
  if (!prompt || btn.disabled) return;

  input.value = '';
  btn.disabled = true;
  btn.innerHTML = '<span class="spinner"></span>';

  // Append user message
  const userDiv = document.createElement('div');
  userDiv.className = 'message-user';
  userDiv.textContent = prompt;
  chat.appendChild(userDiv);
  chat.scrollTop = chat.scrollHeight;

  // Agent container
  const agentDiv = document.createElement('div');
  agentDiv.className = 'message-agent';
  agentDiv.innerHTML = '<div class="agent-final" style="color:var(--text-muted)">⏳ Qwen is thinking and generating tool calls...</div>';
  chat.appendChild(agentDiv);
  chat.scrollTop = chat.scrollHeight;

  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ prompt: prompt })
    });
    const data = await res.json();
    agentDiv.innerHTML = '';

    if (data.steps && data.steps.length > 0) {
      for (const step of data.steps) {
        if (step.type === 'tool_call') {
          const card = document.createElement('div');
          card.className = 'card-tool';
          card.innerHTML = `
            <div class="card-tool-header">🛠️ Tool Call: ${step.tool}</div>
            <div class="card-tool-args">${JSON.stringify(step.arguments, null, 2)}</div>
          `;
          agentDiv.appendChild(card);
        } else if (step.type === 'tool_result') {
          const lastCard = agentDiv.querySelector('.card-tool:last-child');
          if (lastCard) {
            const resDiv = document.createElement('div');
            resDiv.className = 'card-tool-result';
            resDiv.textContent = step.output;
            lastCard.appendChild(resDiv);
          }
        } else if (step.type === 'final_answer') {
          const ans = document.createElement('div');
          ans.className = 'agent-final';
          ans.textContent = step.content;
          agentDiv.appendChild(ans);
        } else if (step.type === 'error') {
          const err = document.createElement('div');
          err.className = 'agent-final';
          err.style.color = '#f87171';
          err.textContent = step.content;
          agentDiv.appendChild(err);
        }
      }
    } else {
      agentDiv.innerHTML = '<div class="agent-final">No response generated.</div>';
    }
  } catch (err) {
    agentDiv.innerHTML = `<div class="agent-final" style="color:#f87171">Connection error: ${err.message}</div>`;
  } finally {
    btn.disabled = false;
    btn.innerHTML = 'Send';
    chat.scrollTop = chat.scrollHeight;
  }
}
</script>
</body>
</html>
"""

class AgentHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            page = HTML_PAGE.replace("WORKSPACE_PLACEHOLDER", WORKSPACE)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page.encode("utf-8"))
        elif self.path == "/api/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ready", "model": MODEL, "workspace": WORKSPACE}).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path == "/api/chat":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            data = json.loads(body)
            prompt = data.get("prompt", "")

            steps = run_agent_loop(prompt)

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"steps": steps}).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass

def start_server():
    server = HTTPServer(("127.0.0.1", PORT), AgentHandler)
    print(f"Qwen Agent Web Server started at http://localhost:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    start_server()
