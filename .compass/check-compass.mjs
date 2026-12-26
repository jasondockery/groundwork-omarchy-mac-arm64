#!/usr/bin/env node
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { fileURLToPath } from 'node:url'

export const LOCK_PATH = '.compass/compass.lock.json'
const HEX40 = /^[0-9a-f]{40}$/u
const HEX64 = /^[0-9a-f]{64}$/u
const SKILL_NAME = /^[a-z0-9][a-z0-9-]*$/u
const ALLOWED_COMPASS_ENTRIES = new Set(['COMPASS.md', 'check-compass.mjs', 'compass.lock.json'])

export function stripWindowsExtendedPrefix(value) {
  if (typeof value !== 'string') return ''
  if (/^\\\\\?\\UNC\\/iu.test(value)) return `\\\\${value.slice(8)}`
  if (value.startsWith('\\\\?\\')) return value.slice(4)
  return value
}

export function normalizeTargetRoot(root) {
  const cleaned = stripWindowsExtendedPrefix(root)
  return path.resolve(cleaned)
}

function sha256(bytes) {
  return createHash('sha256').update(bytes).digest('hex')
}

function isSafeRelative(rel) {
  if (typeof rel !== 'string' || rel.length === 0 || rel.includes('\\') || rel.includes('\0')) return false
  if (path.posix.isAbsolute(rel) || /^[a-zA-Z]:/u.test(rel)) return false
  return path.posix.normalize(rel) === rel && !rel.split('/').includes('..')
}

function countLines(text) {
  if (text.length === 0) return 0
  return text.endsWith('\n') ? text.split('\n').length - 1 : text.split('\n').length
}

function parseFrontmatter(text) {
  const match = text.match(/^---\r?\nname: ([^\r\n]+)\r?\ndescription: ([^\r\n]+)\r?\n---\r?\n/u)
  return match ? { name: match[1], description: match[2] } : null
}

function readRegularNoSymlink(root, rel) {
  const parts = rel.split('/')
  let current = root
  for (let i = 0; i < parts.length; i += 1) {
    current = path.join(current, parts[i])
    let stat
    try {
      stat = fs.lstatSync(current)
    } catch {
      return { error: `missing file: ${rel}` }
    }
    if (stat.isSymbolicLink()) return { error: `symlink not permitted in managed path: ${rel}` }
    if (i < parts.length - 1 && !stat.isDirectory()) return { error: `non-directory ancestor: ${rel}` }
    if (i === parts.length - 1 && !stat.isFile()) return { error: `not a regular file: ${rel}` }
  }
  return { bytes: fs.readFileSync(current) }
}

function validateLockShape(lock, problems) {
  if (!lock || typeof lock !== 'object' || Array.isArray(lock)) {
    problems.push('compass.lock.json must be a JSON object')
    return false
  }
  if (lock.schema !== 'compass.lock' || lock.schemaVersion !== 2) {
    problems.push('compass.lock.json must have schema "compass.lock" and schemaVersion 2')
  }
  if (!lock.source || typeof lock.source.repository !== 'string' || !HEX40.test(lock.source.commit ?? '') ||
      !HEX40.test(lock.source.tree ?? '') || !HEX64.test(lock.source.fingerprintSha256 ?? '')) {
    problems.push('compass.lock.json has invalid source identity')
  }
  if (!lock.artifact || !HEX64.test(lock.artifact.sha256 ?? '') || !Number.isSafeInteger(lock.artifact.bytes) || lock.artifact.bytes <= 0) {
    problems.push('compass.lock.json has invalid artifact identity')
  }
  if (!Array.isArray(lock.skills) || lock.skills.length === 0 || lock.skills.some((s) => !SKILL_NAME.test(s))) {
    problems.push('compass.lock.json has invalid skills list')
  } else if (JSON.stringify(lock.skills) !== JSON.stringify([...new Set(lock.skills)].sort())) {
    problems.push('compass.lock.json skills must be sorted and unique')
  }
  if (!Array.isArray(lock.files) || lock.files.length === 0) {
    problems.push('compass.lock.json must contain a non-empty files array')
    return false
  }
  return true
}

export function inspectCompassProjection(root = process.cwd()) {
  const problems = []
  const target = normalizeTargetRoot(root)
  const compassDir = path.join(target, '.compass')
  if (!fs.existsSync(compassDir)) {
    return { ok: false, problems: ['missing .compass directory'], lock: null }
  }
  for (const entry of fs.readdirSync(compassDir).sort()) {
    if (!ALLOWED_COMPASS_ENTRIES.has(entry)) {
      problems.push(`unexpected file in .compass/: .compass/${entry}`)
    }
  }
  const lockRead = readRegularNoSymlink(target, LOCK_PATH)
  if (lockRead.error) return { ok: false, problems: [...problems, lockRead.error], lock: null }
  let lock
  try {
    lock = JSON.parse(lockRead.bytes.toString('utf8'))
  } catch (error) {
    return { ok: false, problems: [...problems, `invalid JSON in ${LOCK_PATH}: ${error.message}`], lock: null }
  }
  if (!validateLockShape(lock, problems)) return { ok: false, problems, lock }

  const seenPaths = new Set()
  const fileBytes = new Map()
  let prevPath = ''
  for (const entry of lock.files) {
    if (!entry || !isSafeRelative(entry.path) || !HEX64.test(entry.sha256 ?? '') || !Number.isSafeInteger(entry.bytes) || entry.bytes < 0) {
      problems.push(`invalid lock file entry: ${JSON.stringify(entry)}`)
      continue
    }
    if (seenPaths.has(entry.path) || (prevPath && entry.path < prevPath)) {
      problems.push(`lock files must be sorted and unique: ${entry.path}`)
    }
    seenPaths.add(entry.path)
    prevPath = entry.path
    const read = readRegularNoSymlink(target, entry.path)
    if (read.error) {
      problems.push(read.error)
      continue
    }
    if (read.bytes.length !== entry.bytes || sha256(read.bytes) !== entry.sha256) {
      problems.push(`digest or byte mismatch: ${entry.path}`)
      continue
    }
    fileBytes.set(entry.path, read.bytes)
  }

  for (const req of ['.compass/COMPASS.md', '.compass/check-compass.mjs']) {
    if (!seenPaths.has(req)) problems.push(`lock is missing required file: ${req}`)
  }

  for (const skill of lock.skills ?? []) {
    const canonicalPath = `skills/${skill}/SKILL.md`
    const yamlPath = `skills/${skill}/agents/openai.yaml`
    const agentsPath = `.agents/skills/${skill}/SKILL.md`
    const claudePath = `.claude/skills/${skill}/SKILL.md`
    for (const p of [canonicalPath, yamlPath, agentsPath, claudePath]) {
      if (!seenPaths.has(p)) problems.push(`lock missing skill asset: ${p}`)
    }
    const canonical = fileBytes.get(canonicalPath)
    const agents = fileBytes.get(agentsPath)
    const claude = fileBytes.get(claudePath)
    if (canonical && agents && claude) {
      if (!agents.equals(claude)) problems.push(`discovery adapters differ for skill: ${skill}`)
      const fm = parseFrontmatter(canonical.toString('utf8'))
      const afm = parseFrontmatter(agents.toString('utf8'))
      if (!fm || fm.name !== skill) problems.push(`invalid frontmatter in ${canonicalPath}`)
      else if (!afm || afm.name !== fm.name || afm.description !== fm.description) {
        problems.push(`adapter frontmatter drift for skill: ${skill}`)
      }
      if (!agents.toString('utf8').includes(`../../../skills/${skill}/SKILL.md`)) {
        problems.push(`adapter missing canonical pointer for skill: ${skill}`)
      }
    }
  }

  const agentsMd = path.join(target, 'AGENTS.md')
  if (fs.existsSync(agentsMd) && fs.lstatSync(agentsMd).isFile()) {
    const lines = countLines(fs.readFileSync(agentsMd, 'utf8'))
    if (lines > 100) problems.push(`AGENTS.md exceeds 100 lines (${lines})`)
  }
  for (const adapter of ['CLAUDE.md', 'GEMINI.md']) {
    const p = path.join(target, adapter)
    if (fs.existsSync(p) && fs.lstatSync(p).isFile()) {
      const text = fs.readFileSync(p, 'utf8')
      if (countLines(text) > 3 || !text.includes('@AGENTS.md')) {
        problems.push(`${adapter} must be a <= 3-line @AGENTS.md adapter`)
      }
    }
  }
  return { ok: problems.length === 0, problems, lock }
}

if (process.argv[1] && path.resolve(stripWindowsExtendedPrefix(process.argv[1])) === fileURLToPath(import.meta.url)) {
  const target = process.argv[2] ?? process.cwd()
  const result = inspectCompassProjection(target)
  if (!result.ok) {
    console.error(`check-compass: failed (${result.problems.length} problem${result.problems.length === 1 ? '' : 's'}):`)
    for (const problem of result.problems) console.error(`- ${problem}`)
    process.exitCode = 1
  } else {
    console.log(`check-compass: passed (${result.lock.files.length} files, ${result.lock.skills.length} skills, commit ${result.lock.source.commit.slice(0, 12)})`)
  }
}
