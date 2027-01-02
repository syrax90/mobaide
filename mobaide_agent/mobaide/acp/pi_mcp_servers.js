// A Pi extension: registers the MCP servers that the PC agent lends to one
// chat. The bridge (pi_bridge.py) loads it with `pi -e` and puts the servers
// in the variable below, in the form of Pi's own mcp.json. They live only in
// that Pi process.
const SERVERS_ENV = "MOBAIDE_PI_MCP_SERVERS";

export default function (pi) {
  // Pi has MCP support since 0.99.0.
  if (typeof pi.registerMcpServer !== "function") return;
  try {
    const servers = JSON.parse(process.env[SERVERS_ENV] || "{}");
    for (const [name, config] of Object.entries(servers)) pi.registerMcpServer(name, config);
  } catch (error) {
    // Pi does not start with an extension that fails to load.
    console.error(`Mobaide: no MCP servers for this chat: ${error}`);
  }
}
