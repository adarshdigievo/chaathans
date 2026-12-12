const fs = require('node:fs');
const path = require('node:path');
const v8 = require('node:v8');

const scopePattern = /^(?:[a-f0-9]{32}|new-(?:[a-f0-9]{32}|general))$/;
const fieldPattern = /^chaathans\.(draft|draft-context|draft-model|draft-file-keys|suggestion-seen)\.(.+)$/;

function composerDrafts(directory) {
  fs.mkdirSync(directory, {recursive:true, mode:0o700});
  function filename(scope, field) {
    if (typeof scope !== 'string' || !scopePattern.test(scope)) throw Error('Unknown draft scope.');
    return path.join(directory, scope + '.' + field);
  }
  function read(file) {
    try { return fs.readFileSync(file); }
    catch (error) { if (error.code === 'ENOENT') return null; throw error; }
  }
  function write(file, data) {
    if (data === null) { fs.rmSync(file, {force:true}); return; }
    const temp = file + '.tmp';
    try {
      fs.writeFileSync(temp, data, {mode:0o600});
      fs.renameSync(temp, file);
    } finally { fs.rmSync(temp, {force:true}); }
  }
  return {
    value(key, value) {
      const match = typeof key === 'string' && key.match(fieldPattern);
      if (!match) throw Error('Unknown draft field.');
      const file = filename(match[2], match[1]);
      if (value === undefined) return read(file)?.toString('utf8') ?? null;
      if (value !== null && (typeof value !== 'string' || value.length > 65536)) throw Error('Draft text is too long.');
      write(file, value);
      return null;
    },
    files(scope, files) {
      const file = filename(scope, 'attachments');
      if (files === undefined) {
        const data = read(file);
        return data ? v8.deserialize(data) : [];
      }
      if (!Array.isArray(files) || files.length > 8) throw Error('A draft can hold up to eight files.');
      let bytes = 0;
      for (const item of files) {
        if (!item || typeof item.name !== 'string' || item.name.length > 1024 ||
            typeof item.key !== 'string' || item.key.length > 128 || typeof item.type !== 'string' || item.type.length > 256 ||
            !Number.isFinite(item.lastModified) || !(item.bytes instanceof Uint8Array)) throw Error('Invalid draft attachment.');
        bytes += item.bytes.byteLength;
      }
      if (bytes > 6 * 1024 * 1024 + 256 * 1024) throw Error('Draft attachments are too large.');
      write(file, files.length ? v8.serialize(files) : null);
    },
  };
}
module.exports = { composerDrafts };
