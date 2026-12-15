-- procedure: gate_record
-- summary: Build a review agent's T2 gate record; the caller writes it with memory_put.
-- args: kind:string, bead:string, rdr:integer?, sha:string, outcome:string, body:string, round:integer?, role:string?, now:string, repo:string
-- grants: none

-- RDR-240 Technical Design 6 (nexus-qo7ie.34). The review agents' gate records in T2
-- project <repo>, the ones the RDR-209 rollup reads by their kind:gate, bead: and rdr:
-- tags. Not the RDR gate flow's records in <repo>_rdr, which keep their titles.
-- Returns {project, title, tags, content}; the caller writes the four fields unchanged
-- with memory_put and no TTL. Nothing here writes, so a caller that edits the tags is
-- not stopped; the lint over the agents' write-back lines and the rollup's own tag check
-- catch it.
--
-- The title is <kind>-<sha>-<bead>-<date>[-r<round>]: the slug Technical Design 6 leaves
-- open is the bead id (RDR-240 gate r2 Significant 6), so two records about one commit for
-- two beads never share a title, and the optional round separates a re-dispatched pass.
-- Two passes of one kind with the same sha, bead, day and round share a title, and the
-- second memory_put replaces the first. Every kind leads the title, where the audit-tag
-- table matches it.
--
-- The one pair that must not share a title is the two reviewers' round-2 confirmations of
-- one commit (gh1706): both write kind "confirm", and the gate needs both. A confirm
-- therefore carries the writer's role (the value it passes as agent= to memory_put:
-- code-review-expert or substantive-critic), which ends the title after the round and is a
-- header field of the record. The same role writing twice keeps one title, so a repeat
-- stays idempotent.
-- A confirm with no role (an older plugin, or a writer that left it out) is not refused:
-- its title ends in b<8 hex>, a digest of its body, and its header says "role: not given".
-- Without a role, then: an identical repeat keeps one record; a reworded rewrite is a
-- second record, not a replacement; and two writers whose text is identical share one
-- record. So pass role. The digest is 64-bit FNV-1a folded to 32 bits, written here
-- because the sandbox offers no hash (string, table, math and utf8 only); it separates
-- records and guards nothing.
-- Other kinds take a role when given and need none.

local args = ...

local KINDS = {"review", "critique", "confirm", "fix-check"}
-- The verdict vocabulary the review agents mandate (their `- **outcome**:` line).
local OUTCOMES = {"justified", "partial", "not-justified"}

local function one_of(name, value, allowed)
  for _, v in ipairs(allowed) do
    if v == value then
      return
    end
  end
  error(name .. " must be one of " .. table.concat(allowed, ", ") .. "; got " .. value, 0)
end

-- b<8 hex> of the body: FNV-1a over the bytes, 64-bit (Lua integers wrap), folded to 32 bits.
local function body_digest(text)
  local h = 0xcbf29ce484222325
  for i = 1, #text do
    h = (h ~ string.byte(text, i)) * 0x100000001b3
  end
  return "b" .. string.format("%08x", (h ~ (h >> 32)) & 0xffffffff)
end

one_of("kind", args.kind, KINDS)
one_of("outcome", args.outcome, OUTCOMES)

local sha = args.sha
if not string.match(sha, "^[0-9a-f]+$") or #sha < 7 or #sha > 64 then
  error("sha must be 7 to 64 lower-case hex digits; got " .. sha, 0)
end

local bead = args.bead
-- Any repo's bead id (nexus-qo7ie.34, ART-12, my-proj-abc12): one token with no space or
-- comma, since the id goes into a comma-separated tag list and the title.
if not string.match(bead, "^[A-Za-z0-9][A-Za-z0-9._-]*$") then
  error("bead must be a bead id such as nexus-qo7ie.34, with no space or comma; got " .. bead, 0)
end

local role = args.role
if role ~= nil then
  -- One token, lower case: it ends the title. A segment that reads as a round (r2), a phase
  -- (p3, phase-3) would be taken for one by the rollup's title readers (gate_ttl's round
  -- reader, title_in_phase), so no such role is accepted.
  if not string.match(role, "^[a-z][a-z0-9-]*$") or #role > 40 then
    error("role must be an agent name such as code-review-expert (lower case, up to 40 characters, no space or comma); got " .. role, 0)
  end
  for segment in string.gmatch(role, "[^-]+") do
    if string.match(segment, "^r%d+$") or string.match(segment, "^p%d+[a-z]?$") or string.match(segment, "^phase%d") then
      error("role must not read as a round or a phase (r2, p3, phase-3); got " .. role, 0)
    end
  end
  if string.find(role, "phase%-%d") then
    error("role must not read as a round or a phase (r2, p3, phase-3); got " .. role, 0)
  end
end

if args.rdr ~= nil and (args.rdr < 1 or args.rdr > 9999) then
  error("rdr must be a positive integer up to 9999; got " .. args.rdr, 0)
end
if args.round ~= nil and (args.round < 1 or args.round > 99) then
  error("round must be an integer from 1 to 99; got " .. args.round, 0)
end

local date = string.match(args.now, "^(%d%d%d%d%-%d%d%-%d%d)T")
if date == nil then
  error("now must be an ISO 8601 UTC time; got " .. args.now, 0)
end

local body = args.body
if string.match(body, "^%s*$") then
  error("body must not be empty", 0)
end
-- A body that carries the agent's verdict block must agree with the outcome it records.
-- The block comes last, so an earlier quoted verdict (an example, a prior round) is not it:
-- the last "**outcome**" line is compared: with a "-" or "*" bullet or none, the colon
-- outside or inside the bold, the value bare, in backticks or in bold.
local stated = nil
for value in string.gmatch("\n" .. body, "\n[ \t]*[-*]?[ \t]*%*%*outcome:?%*%*:?[ \t]*[`*]*([a-z-]+)") do
  stated = value
end
if stated ~= nil and stated ~= args.outcome then
  error("the body's verdict '" .. stated .. "' disagrees with outcome '" .. args.outcome .. "'", 0)
end

local tags = "kind:gate,bead:" .. bead
local fields = "kind: " .. args.kind .. "\n" .. "bead: " .. bead .. "\n"
if args.rdr ~= nil then
  local rdr = string.format("%03d", args.rdr)
  tags = tags .. ",rdr:" .. rdr
  fields = fields .. "rdr: " .. rdr .. "\n"
end
-- The suffix that keeps one confirm of a commit from replacing another's.
local suffix = nil
if role ~= nil then
  fields = fields .. "role: " .. role .. "\n"
  suffix = role
elseif args.kind == "confirm" then
  fields = fields .. "role: not given\n"
  suffix = body_digest(body)
end
fields = fields .. "sha: " .. sha .. "\n" .. "outcome: " .. args.outcome .. "\n" .. "date: " .. date .. "\n"

return {
  project = args.repo,
  title = args.kind .. "-" .. sha .. "-" .. bead .. "-" .. date
    .. (args.round ~= nil and ("-r" .. string.format("%d", args.round)) or "")
    .. (suffix ~= nil and ("-" .. suffix) or ""),
  tags = tags,
  -- The record's own fields first: the reader takes the first match, so a line in the
  -- body never stands in for one of them.
  content = fields .. "\n" .. body,
}
