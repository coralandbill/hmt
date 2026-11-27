const crypto = require('crypto');
const { sm2 } = require('./node_modules/sm-crypto');

let input = '';
process.stdin.on('data', (d) => { input += d; });
process.stdin.on('end', () => {
  try {
    const cmd = JSON.parse(input);
    if (cmd.op === 'genrsa') {
      const { publicKey, privateKey } = crypto.generateKeyPairSync('rsa', {
        modulusLength: 2048,
        publicKeyEncoding: { type: 'spki', format: 'der' },
        privateKeyEncoding: { type: 'pkcs8', format: 'pem' },
      });
      process.stdout.write(JSON.stringify({
        publicKey: publicKey.toString('base64'),
        privateKey,
      }));
      return;
    }
    if (cmd.op === 'encrypt') {
      const b64 = Buffer.from(cmd.text, 'utf8').toString('base64');
      const cipher = sm2.doEncrypt(b64, cmd.publicKey, 0);
      process.stdout.write('04' + cipher);
      return;
    }
    if (cmd.op === 'decrypt') {
      const key = cmd.privateKey;
      const out = (cmd.items || []).map((item) => {
        try {
          return crypto.privateDecrypt(
            { key, padding: crypto.constants.RSA_PKCS1_PADDING },
            Buffer.from(item, 'base64')
          ).toString('utf8');
        } catch (e) {
          return item;
        }
      });
      process.stdout.write(JSON.stringify(out));
      return;
    }
    process.stderr.write('unknown op');
    process.exit(1);
  } catch (e) {
    process.stderr.write(String((e && e.stack) || e));
    process.exit(1);
  }
});
