"""Extract the start of a North of Byzantium bulletin in a bounded child process."""
from io import BytesIO
import resource
import sys


def main():
    resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (256 * 1024**2,) * 2)
    from pypdf import PdfReader

    bulletin = PdfReader(BytesIO(sys.stdin.buffer.read(4_000_000)))
    for page in bulletin.pages[:4]:
        print(page.extract_text()[:6500])


if __name__ == "__main__":
    main()
