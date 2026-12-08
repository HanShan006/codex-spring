.PHONY: test run lint help

help:
	@echo "test  - 运行离线单测"
	@echo "lint  - 语法检查"
	@echo "run   - 按环境变量启动代理"

test:
	python3 -m unittest discover -s tests -v

lint:
	python3 -m py_compile spring_proxy.py

run:
	python3 spring_proxy.py
