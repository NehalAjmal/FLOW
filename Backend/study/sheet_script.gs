// Google Apps Script for the FLOW beta study sheet.
// Paste this into Extensions > Apps Script of the study Google Sheet, set TOKEN,
// then Deploy > New deployment > Web app (Execute as: Me, Who has access: Anyone).
// The web app URL goes into STUDY_URL, and the same TOKEN into STUDY_TOKEN.
//
// Each ended session arrives as one row on the "sessions" tab. New fields add new
// columns by themselves. A session sent again (e.g. its ratings came in later)
// replaces its earlier row, so each session is stored once.
//
// After pasting a new version: Deploy > Manage deployments > (pencil) Edit >
// Version: New version > Deploy. That keeps the same web app URL. Do NOT use
// "New deployment": that makes a new URL the testers' copies don't know.

const TOKEN = 'PUT-A-LONG-RANDOM-SECRET-HERE';

function doPost(e) {
  const body = JSON.parse(e.postData.contents);
  if (body.token !== TOKEN) return ContentService.createTextOutput('denied');
  const row = body.row || {};

  const lock = LockService.getScriptLock();
  lock.waitLock(20000);                       // two testers sending at once
  try {
    const book = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = book.getSheetByName('sessions') || book.insertSheet('sessions');

    let headers = sheet.getLastRow() ? sheet.getRange(1, 1, 1, sheet.getLastColumn()).getValues()[0] : [];
    const missing = Object.keys(row).filter(k => headers.indexOf(k) < 0);
    if (missing.length) {
      headers = headers.concat(missing);
      sheet.getRange(1, 1, 1, headers.length).setValues([headers]);
    }

    const idCol = headers.indexOf('session_id') + 1;
    if (sheet.getLastRow() > 1) {
      const ids = sheet.getRange(2, idCol, sheet.getLastRow() - 1, 1).getValues().flat();
      const at = ids.indexOf(row.session_id);
      if (at >= 0) {                          // already stored: replace it with the newer row
        const values = headers.map(h => (row[h] === undefined || row[h] === null) ? '' : row[h]);
        sheet.getRange(at + 2, 1, 1, values.length).setValues([values]);
        return ContentService.createTextOutput('ok');
      }
    }
    sheet.appendRow(headers.map(h => (row[h] === undefined || row[h] === null) ? '' : row[h]));
    return ContentService.createTextOutput('ok');
  } finally {
    lock.releaseLock();
  }
}
