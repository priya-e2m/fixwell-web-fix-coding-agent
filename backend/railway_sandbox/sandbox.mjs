import { readFileSync } from 'node:fs'
import { Sandbox } from 'railway'

const input = JSON.parse(readFileSync(0, 'utf8'))
const emit = (value) => process.stdout.write(JSON.stringify(value))

if (input.action === 'create') {
  const sandbox = await Sandbox.create({ networkIsolation: 'ISOLATED' })
  emit({ id: sandbox.id })
} else {
  const sandbox = await Sandbox.connect(input.id)
  if (input.action === 'write_files') {
    for (const file of input.files) {
      if (!file.path || file.path.startsWith('/') || file.path.split('/').includes('..')) throw new Error('Unsafe file path')
      await sandbox.files.write(`/workspace/${file.path}`, file.content)
    }
    emit({ ok: true })
  } else if (input.action === 'install') {
    const command = input.has_lock ? 'npm ci' : 'npm install --no-save'
    const result = await sandbox.exec(command, { cwd: '/workspace', timeoutSec: 180, ephemeral: true, maxOutputBytes: 12000 })
    if (result.exitCode !== 0) throw new Error(`Dependency setup failed (exit ${result.exitCode}): ${result.stderr}`)
    emit({ exitCode: result.exitCode, stdout: result.stdout, stderr: result.stderr })
  } else if (input.action === 'exec') {
    const command = String(input.command || '')
    const safeChars = /^(npm|pnpm|yarn)( [A-Za-z0-9._:@+/-]+){1,3}$/
    const buildCommand = /^(npm|pnpm) run [A-Za-z0-9._:@+-]+$|^yarn [A-Za-z0-9._:@+-]+$/
    const testCommand = /^(npm|pnpm|yarn) test$|^(npm|pnpm) test -- --run$|^(npm|pnpm) run [A-Za-z0-9._:@+-]+$|^yarn [A-Za-z0-9._:@+-]+$/
    if (!safeChars.test(command) || !(buildCommand.test(command) || testCommand.test(command))) throw new Error('Command is outside the fixed package-script allowlist')
    const result = await sandbox.exec(command, { cwd: '/workspace', timeoutSec: 90, ephemeral: true, maxOutputBytes: 12000 })
    emit({ exitCode: result.exitCode, stdout: result.stdout, stderr: result.stderr, timedOut: result.timedOut })
  } else if (input.action === 'destroy') {
    await sandbox.destroy()
    emit({ ok: true })
  } else {
    throw new Error('Unknown runner action')
  }
}
