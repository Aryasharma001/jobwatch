from jobwatch import net

REAL_PROBE = net.probe
net.probe = lambda url, timeout=10: (200, url, "")
