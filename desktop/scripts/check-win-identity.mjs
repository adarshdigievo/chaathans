import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { Data, NtExecutable, NtExecutableResource, Resource } from 'resedit';

const [kind, file] = process.argv.slice(2);
if (!file || !['app', 'setup'].includes(kind)) throw new Error('Supply app or setup and the executable to inspect.');
const product = JSON.parse(await fs.readFile(new URL('../package.json', import.meta.url), 'utf8'));
const { productName: name, version } = product;
const setup = kind === 'setup';
const expected = {
  ProductName: name, CompanyName: product.author, LegalCopyright: product.copyright,
  FileDescription: setup ? name + ' Setup' : product.description,
  InternalName: setup ? name + ' Setup' : name,
  OriginalFilename: setup ? name + '-' + version + '-win-x64-Setup.exe' : name + '.exe',
  ProductVersion: version, FileVersion: version,
};
const entries = NtExecutableResource.from(NtExecutable.from(await fs.readFile(file), { ignoreCert: true })).entries;
const infos = Resource.VersionInfo.fromEntries(entries);
assert.ok(infos.length, 'Missing executable version resource');
for (const info of infos) {
  const languages = info.getAllLanguagesForStringValues();
  assert.ok(languages.length, 'No localized version properties');
  for (const language of languages) {
    const actual = info.getStringValues(language);
    for (const [key, value] of Object.entries(expected)) assert.equal(actual[key], value, key);
  }
  const [major, minor, patch] = version.split('.').map(Number);
  for (const key of ['fileVersion', 'productVersion']) {
    assert.equal(info.fixedInfo[key + 'MS'], major * 65536 + minor);
    assert.equal(info.fixedInfo[key + 'LS'], patch * 65536);
  }
}
const hash = data => createHash('sha256').update(Buffer.from(data)).digest('hex');
const icons = Data.IconFile.from(await fs.readFile(new URL('../assets/chaathans.ico', import.meta.url))).icons;
const expectedImages = icons.map(icon => hash(icon.data.isRaw() ? icon.data.bin : icon.data.generate())).sort();
const [group] = Resource.IconGroupEntry.fromEntries(entries);
assert.ok(group, 'Missing primary application icon');
const images = group.icons.map(icon => {
  const image = entries.find(entry => entry.type === 3 && entry.id === icon.iconID && entry.lang === group.lang);
  assert.ok(image, 'Missing icon resource ' + icon.iconID);
  return hash(image.bin);
}).sort();
assert.deepEqual(images, expectedImages, 'Windows icon resources differ from the product artwork');
console.log('Verified Windows ' + kind + ' branding, numeric and displayed versions, publisher, copyright and ' + icons.length + ' exact icon images.');
