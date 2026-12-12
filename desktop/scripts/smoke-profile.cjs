const fs = require('node:fs');
const path = require('node:path');

function disableAutomaticUpdates(dataDir) {
  const directory = path.join(dataDir, 'desktop', 'updates');
  fs.mkdirSync(directory, { recursive: true });
  fs.writeFileSync(path.join(directory, 'settings.json'), JSON.stringify({ automatic: false }));
}

module.exports = { disableAutomaticUpdates };
