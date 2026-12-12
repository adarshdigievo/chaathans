const fs = require('node:fs');
const path = require('node:path');
const { createHash, randomUUID } = require('node:crypto');

// Local development credentials are scoped to one Chaathans project and one
// exact origin, including port. Persist only when OS encryption is available.
function localCredentials(directory, safeStorage) {
  const session = new Map();
  const canSave = () => safeStorage.isEncryptionAvailable() &&
    (process.platform !== 'linux' || safeStorage.getSelectedStorageBackend() !== 'basic_text');
  function key(project, origin) {
    if (!/^[a-f0-9]{32}$/.test(project)) throw Error('Open a project to configure local sign-in.');
    return createHash('sha256').update(project+'\n'+origin).digest('hex');
  }
  function set(project, origin, pair, persist) {
    const id = key(project, origin), file = path.join(directory,id);
    if (pair === null) {
      fs.rmSync(file,{force:true}); session.delete(id); return;
    }
    if (typeof pair?.username !== 'string' || !pair.username.trim() || pair.username.length > 1024 ||
        typeof pair?.password !== 'string' || !pair.password || pair.password.length > 4096) throw Error('Enter a username and password.');
    const value = {username:pair.username,password:pair.password};
    if (persist) {
      if (!canSave()) throw Error('Secure storage is unavailable. Uncheck Remember after restart to use this sign-in for this session.');
      fs.mkdirSync(directory,{mode:0o700,recursive:true});
      const temp = file+'.'+randomUUID();
      try {
        fs.writeFileSync(temp,safeStorage.encryptString(JSON.stringify(value)),{mode:0o600,flag:'wx'});
        fs.renameSync(temp,file);
      } finally { fs.rmSync(temp,{force:true}); }
    } else fs.rmSync(file,{force:true});
    session.set(id,value);
  }
  function get(project,origin) {
    const id = key(project,origin);
    if (session.has(id)) return session.get(id);
    const file = path.join(directory,id);
    if (!fs.existsSync(file)) return null;
    try {
      const value = JSON.parse(safeStorage.decryptString(fs.readFileSync(file)));
      session.set(id,value); return value;
    } catch { throw Error('The saved local sign-in is unavailable. Add it again in Browser options.'); }
  }
  return {set,get};
}
module.exports = {localCredentials};
