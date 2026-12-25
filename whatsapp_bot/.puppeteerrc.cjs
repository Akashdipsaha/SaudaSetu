// Chrome for WhatsApp Web is kept INSIDE this folder (not the user's
// profile), so the app works the same whichever Windows / Linux account
// runs it, and a rebuild or a move takes it along.
const { join } = require('path');
module.exports = { cacheDirectory: join(__dirname, '.cache', 'puppeteer') };
