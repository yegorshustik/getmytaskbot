SERVER=ubuntu@92.5.42.221
SSH_KEY=~/.ssh/id_ed25519
APP_DIR=/home/ubuntu/getmytaskbot

test:
	python3 -m pytest tests/ -v

hooks:
	git config core.hooksPath .githooks
	@echo "✅ Pre-commit hook активирован"

# Push to main → GitHub Actions runs the tests and deploys (.github/workflows/deploy.yml).
deploy:
	git push
	@echo "🚀 Запушено. GitHub Actions прогонит тесты и задеплоит: gh run watch"

# Fallback: deploy straight from this Mac, bypassing GitHub Actions.
deploy-manual:
	git push
	ssh -i $(SSH_KEY) $(SERVER) "cd $(APP_DIR) && git pull && sudo systemctl restart taskbot"
	@echo "✅ Задеплоено!"

logs:
	ssh -i $(SSH_KEY) $(SERVER) "sudo journalctl -u taskbot -f"

status:
	ssh -i $(SSH_KEY) $(SERVER) "sudo systemctl status taskbot"

restart:
	ssh -i $(SSH_KEY) $(SERVER) "sudo systemctl restart taskbot"

ssh:
	ssh -i $(SSH_KEY) $(SERVER)
