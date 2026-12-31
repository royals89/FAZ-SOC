"""SYNTHETIC TEST FIXTURES - NOT REAL FORTIANALYZER OUTPUT.

These lines are hand-built from the field names and the sample layout in the
FortiOS 7.6.4 Log Reference (date= time= logid= type= subtype= level= vd= ...).
Addresses are from the RFC 5737 / RFC 1918 documentation ranges, serial numbers
and names are invented. The exact layout FortiAnalyzer 7.6.9 forwards (header,
devname, escaping) is UNVERIFIED and must be re-tested with real samples.
"""

TRAFFIC = (
    'date=2026-01-15 time=10:15:30 devname="FGT-TEST-01" devid="FGTESTSN00000001" eventtime=1768472130123456789 '
    'tz="+0530" logid="0000000013" type="traffic" subtype="forward" level="notice" vd="root" srcip=10.1.1.10 '
    'srcport=51544 srcintf="port1" dstip=198.51.100.20 dstport=443 dstintf="port2" policyid=12 sessionid=987654 '
    'proto=6 action="close" service="HTTPS" app="HTTPS.BROWSER" duration=12 sentbyte=1200 rcvdbyte=5300 '
    'user="test.user" srccountry="Reserved" dstcountry="Reserved"'
)

DENY = (
    'date=2026-01-15 time=10:15:31 devname="FGT-TEST-02" devid="FGTESTSN00000002" tz="+0530" logid="0000000013" '
    'type="traffic" subtype="forward" level="notice" vd="root" srcip=203.0.113.9 srcport=40000 dstip=10.1.1.5 '
    'dstport=3389 proto=6 action="deny" policyid=0 service="RDP"'
)

ADMIN_LOGIN_FAIL = (
    'date=2026-01-15 time=10:16:00 devname="FGT-TEST-01" devid="FGTESTSN00000001" tz="+0530" logid="0100032002" '
    'type="event" subtype="system" level="alert" vd="root" logdesc="Admin login failed" sn="0" user="admin" ui="https(203.0.113.9)" '
    'method="https" srcip=203.0.113.9 dstip=10.1.1.1 action="login" status="failed" reason="name_invalid" '
    'msg="Administrator admin login failed from https(203.0.113.9) because of invalid user name"'
)

SSLVPN_LOGIN_FAIL = (
    'date=2026-01-15 time=10:17:00 devname="FGT-TEST-01" devid="FGTESTSN00000001" tz="+0530" logid="0101039426" '
    'type="event" subtype="vpn" level="alert" vd="root" logdesc="SSL VPN login fail" action="ssl-login-fail" '
    'tunneltype="ssl-web" tunnelid=0 remip=203.0.113.50 user="jdoe" group="N/A" reason="sslvpn_login_permission_denied" '
    'msg="SSL user failed to logged in"'
)

IPS = (
    'date=2026-01-15 time=10:18:00 devname="FGT-TEST-02" devid="FGTESTSN00000002" tz="+0530" logid="0419016384" '
    'type="utm" subtype="ips" level="alert" vd="root" severity="high" srcip=203.0.113.77 dstip=10.1.1.20 srcport=4444 '
    'dstport=80 proto=6 action="dropped" policyid=5 attack="Test.Signature.Name" attackid=12345 '
    'ref="http://www.fortinet.com/ids/VID12345" profile="default" msg="applications3: Test.Signature.Name"'
)

QUOTED = (
    'date=2026-01-15 time=10:19:00 devid="FGTESTSN00000003" logid="0100044546" type="event" subtype="system" '
    'level="information" logdesc="Attribute configured" user="admin" ui="GUI(10.1.1.9)" action="Edit" '
    'cfgpath="firewall.policy" cfgattr="comments[old value->a \\"quoted\\" word and a back\\\\slash]" msg="Edit firewall.policy 12"'
)

ALL = [TRAFFIC, DENY, ADMIN_LOGIN_FAIL, SSLVPN_LOGIN_FAIL, IPS, QUOTED]


def generate(n: int, pad_to: int = 0):
    """Yield n distinct synthetic traffic lines (optionally padded to ~pad_to bytes)."""
    for i in range(n):
        line = (
            f'date=2026-01-15 time=10:{(i // 60) % 60:02d}:{i % 60:02d} devname="FGT-TEST-{i % 20:02d}" '
            f'devid="FGTESTSN{i % 20:08d}" tz="+0530" logid="0000000013" type="traffic" subtype="forward" '
            f'level="notice" vd="root" srcip=10.1.{(i >> 8) % 256}.{i % 256} srcport={1024 + i % 60000} '
            f'dstip=198.51.100.{i % 254 + 1} dstport=443 proto=6 action="close" policyid={i % 50} '
            f'sessionid={i} service="HTTPS" sentbyte={i * 7 % 100000} rcvdbyte={i * 13 % 100000} seq={i}'
        )
        if pad_to and len(line) < pad_to:
            line += ' msg="' + "x" * (pad_to - len(line) - 7) + '"'
        yield line
