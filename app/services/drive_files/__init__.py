"""Questions about one file in the user's Google Drive, asked in chat.

``request`` recognises the turn ("tóm tắt file X trên Drive"), ``reader`` finds the file by
name and reads its text (Workspace MCP when enabled, else the Drive REST API, read-only
scope either way), and ``answer`` has the model answer from that text alone, inside an
untrusted-content boundary.
"""
