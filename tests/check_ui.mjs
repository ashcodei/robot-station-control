import fs from "node:fs";

const html = fs.readFileSync("web_control_two_hands_ui.html", "utf8");
const match = html.match(/<script>([\s\S]*?)<\/script>/);
if (!match) throw new Error("No inline browser script found");
new Function(match[1]);
console.log("browser script syntax: ok");
