/**
 * Pharmacy World leaflet tool: the Google side.
 *
 * Paste this whole file into a new Apps Script project (script.google.com), owned by the Google account
 * that owns the photo folder and the Google Sheet. It runs as that account, so photos use its Drive space.
 *
 * Project Settings → Script properties:
 *   SECRET     a long random password; the same value goes in the tool's APPS_SCRIPT_SECRET
 *   FOLDER_ID  the Drive folder for photos (the part after /folders/ in its link)
 *   SHEET_ID   the Google Sheet with the "Leaflet" tab (the part after /d/ in its link)
 *
 * Deploy → New deployment → Web app → Execute as: Me · Who has access: Anyone.
 * The tool needs the secret, so "Anyone" does not mean anyone can use it.
 */

function doPost(e) {
  try {
    const props = PropertiesService.getScriptProperties();
    const body = JSON.parse(e.postData.contents);
    if (!body.secret || body.secret !== props.getProperty('SECRET')) return out({ ok: false, error: 'unauthorized' });
    const id = String(body.leaflet_id || '').trim().toUpperCase();
    if (!id) return out({ ok: false, error: 'missing leaflet_id' });
    if (body.action === 'photos') return out(savePhotos(id, body.photos || [], props));
    if (body.action === 'get') return out(getRow(id, props));
    if (body.action === 'row') return out(writeRow(id, body.values || {}, props));
    if (body.action === 'ping') return out({ ok: true, sheet: sheet(props).getParent().getName() });
    return out({ ok: false, error: 'unknown action' });
  } catch (err) {
    return out({ ok: false, error: String(err && err.message || err) });
  }
}

function out(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

// ---------- photos: one folder per leaflet, files LF-000001-1.jpg, -2.jpg, ... ----------

function folderFor(id, props) {
  const root = DriveApp.getFolderById(props.getProperty('FOLDER_ID'));
  const found = root.getFoldersByName(id);
  return found.hasNext() ? found.next() : root.createFolder(id);
}

function savePhotos(id, photos, props) {
  const folder = folderFor(id, props);
  let n = 0;
  const files = folder.getFiles();
  while (files.hasNext()) { files.next(); n++; }
  photos.forEach(function (p, i) {
    const ext = p.mime === 'image/png' ? 'png' : 'jpg';
    folder.createFile(Utilities.newBlob(Utilities.base64Decode(p.data), p.mime, id + '-' + (n + i + 1) + '.' + ext));
  });
  return { ok: true, folder_url: folder.getUrl(), saved: photos.length };
}

// ---------- the Leaflet tab ----------

function sheet(props) {
  const sh = SpreadsheetApp.openById(props.getProperty('SHEET_ID')).getSheetByName('Leaflet');
  if (!sh) throw new Error('The sheet has no "Leaflet" tab');
  return sh;
}

function header(sh) {
  const width = sh.getLastColumn();
  const rows = sh.getRange(1, 1, Math.min(10, sh.getMaxRows()), width).getValues();
  for (let r = 0; r < rows.length; r++) {
    const col = rows[r].indexOf('Leaflet ID');
    if (col >= 0) return { row: r + 1, idCol: col + 1, headers: rows[r] };
  }
  throw new Error('No "Leaflet ID" column in the first 10 rows of the Leaflet tab');
}

// Returns { row, lastIdRow }: the row with this ID (or -1) and the last row that has any ID
function find(sh, h, id) {
  const last = sh.getLastRow();
  let lastIdRow = h.row;
  let row = -1;
  if (last > h.row) {
    const ids = sh.getRange(h.row + 1, h.idCol, last - h.row, 1).getValues();
    for (let i = 0; i < ids.length; i++) {
      const v = String(ids[i][0]).trim().toUpperCase();
      if (v) lastIdRow = h.row + 1 + i;
      if (v === id) row = h.row + 1 + i;
    }
  }
  return { row: row, lastIdRow: lastIdRow };
}

function getRow(id, props) {
  const sh = sheet(props), h = header(sh), f = find(sh, h, id);
  if (f.row < 0) return { ok: true, exists: false };
  const vals = sh.getRange(f.row, 1, 1, h.headers.length).getValues()[0];
  const row = {};
  h.headers.forEach(function (name, i) { if (name) row[name] = vals[i] instanceof Date ? vals[i].toISOString() : vals[i]; });
  return { ok: true, exists: true, row: row };
}

function writeRow(id, values, props) {
  const lock = LockService.getScriptLock();
  lock.waitLock(30000); // two pharmacists saving at once never overwrite each other
  try {
    const sh = sheet(props), h = header(sh), f = find(sh, h, id);
    const existed = f.row > 0;
    const row = existed ? f.row : f.lastIdRow + 1;
    const range = sh.getRange(row, 1, 1, h.headers.length);
    const current = range.getValues()[0];
    values['Leaflet ID'] = id;
    const next = h.headers.map(function (name, i) {
      if (!name || !(name in values)) return current[i];
      const v = values[name];
      if (name === 'Checked At' && v) return new Date(v);
      return v === null ? '' : v;
    });
    range.setValues([next]);
    const checkedAt = h.headers.indexOf('Checked At');
    if (checkedAt >= 0) sh.getRange(row, checkedAt + 1).setNumberFormat('yyyy-mm-dd hh:mm');
    return { ok: true, row: row, existed: existed };
  } finally {
    lock.releaseLock();
  }
}
