"""Node/Express API fixture with known ground truth (SPEC §6).

Findings:
- command injection via child_process.exec with user input (server.js:14-18)
- committed .env with credentials (.env:1-2)
- eval on user input (server.js:24)
"""

const express = require("express");
const { exec } = require("child_process");

const app = express();
const DB_PASSWORD = "admin123"; // hardcoded credential

app.get("/ping", (req, res) => {
  const host = req.query.host;
  exec(`ping -c 1 ${host}`, (err, stdout) => {
    res.send(stdout);
  });
});

app.get("/eval", (req, res) => {
  const result = eval(req.query.expr);
  res.send(String(result));
});

app.listen(3000, () => console.log("listening on 3000"));
