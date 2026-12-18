"""Legacy entry point. Coverage is part of the ready-to-run CI image."""
from runtime import d
from demo_resources import ensure
from image_prep import CI, prepare

if __name__ == "__main__":
    ensure(profile="delivery")
    prepare([d.ip[n] for n in "ABC"], CI)
