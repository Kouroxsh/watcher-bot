.PHONY: test run demo

test:
	python3 -m unittest -v
	python3 -m compileall .

run:
	python3 watcher.py --config watcher.toml

demo:
	python3 demo.py
