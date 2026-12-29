"""Apply one checked change to the pinned zsign 0.7 tree before compiling it."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / 'src/bundle.cpp'
text = path.read_text()
call = 'macho.Sign(m_pSignAsset, bForceSign, strBundleId, strInfoSHA1, strInfoSHA256, strCodeResData)'
old = f'if (!{call}) {{'
if text.count(old) != 1:
    raise ValueError('Unexpected zsign version')
# SignNode walks inside out. Keep zsign's normal resource sealing, but use
# the provisioned entitlement set of this executable, never its parent's.
new = """
    const char *dir = getenv("TRIDOCK_ENTITLEMENTS_DIR");
    const string original = m_pSignAsset->m_strEntitleData;
    if (dir && strFolder != "/" && (ZFile::IsPathSuffix(strFolder, ".appex")
            || ZFile::IsPathSuffix(strFolder, ".app"))) {
        string filename = string(dir) + "/" + strFolder + ".plist";
        string entitlements;
        if (!ZFile::ReadFile(filename.c_str(), entitlements) || entitlements.empty()) {
            return false;
        }
        m_pSignAsset->m_strEntitleData = entitlements;
    }
    const bool signedOK = """ + call + """;
    m_pSignAsset->m_strEntitleData = original;
    if (!signedOK) {"""
path.write_text('#include <cstdlib>\n' + text.replace(old, new))

# The original binary embeds exactly two historical issuers. Allow a builder
# to supply a verified PEM intermediate and root (checked by signing.py).
path = path.parent / 'openssl.cpp'
text = path.read_text()
for old, new in [
    ('if (0x817d2f7a == issuerHash) {', '''const char *issuerFile = getenv("TRIDOCK_SIGN_ISSUER");
    const char *rootFile = getenv("TRIDOCK_SIGN_ROOT");
    if (issuerFile && rootFile) {
        bother1 = BIO_new_file(issuerFile, "rb");
    } else if (0x817d2f7a == issuerHash) {'''),
    ('BIO* bother2 = BIO_new_mem_buf(s_szAppleRootCACert,',
     '''BIO* bother2 = issuerFile && rootFile ? BIO_new_file(rootFile, "rb") :
        BIO_new_mem_buf(s_szAppleRootCACert,'''),
]:
    if text.count(old) != 1:
        raise ValueError('Unexpected zsign issuer selection')
    text = text.replace(old, new)
path.write_text('#include <cstdlib>\n' + text)

# In -2 mode the SHA-256 directory moves into the primary slot. Upstream
# still hashes the empty alternate, and advertises two hashes for one slot.
path = path.parent / 'signing.cpp'
text = path.read_text()
old = '''ZSHA::SHA256(strAltnateCodeDirectorySlot, strAltnateCodeDirectorySlot256);

\tsize_t cdHashSize = strCodeDirectorySlotSHA1.size();
\tjvHashes["cdhashes"][0].assign_data(strCodeDirectorySlotSHA1.data(), cdHashSize);
\tjvHashes["cdhashes"][1].assign_data(strAltnateCodeDirectorySlot256.data(), cdHashSize);'''
if text.count(old) != 1:
    raise ValueError('Unexpected zsign hash agility implementation')
path.write_text(text.replace(old, '''const bool single = strAltnateCodeDirectorySlot.empty();
    ZSHA::SHA256(single ? strCodeDirectorySlot : strAltnateCodeDirectorySlot, strAltnateCodeDirectorySlot256);
    if (!single) {
        jvHashes["cdhashes"][0].assign_data(strCodeDirectorySlotSHA1.data(), 20);
    }
    jvHashes["cdhashes"][single ? 0 : 1].assign_data(strAltnateCodeDirectorySlot256.data(), 20);'''))
