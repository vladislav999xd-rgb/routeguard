# Смена пароля команды `comanda`

Откройте защищённый терминал на своём компьютере и подключитесь к SprintHost своим SSH-ключом:

```powershell
ssh -i "$env:USERPROFILE\.ssh\routeguard_sprinthost_ed25519" a1239227@irbitdp.ru
```

На сервере выполните:

```bash
cd ~/domains/irbitdp.ru/routeguard_app
.venv/bin/python manage.py changepassword comanda
```

Django попросит новый пароль дважды; ввод не отображается. Затем выйдите из сайта и войдите снова на `https://irbitdp.ru/app`. Не передавайте пароль в чат и не сохраняйте его в `.env`, GitHub, командной строке или установщике. После смены пароля прежние сеансы этого аккаунта перестанут проходить проверку хеша сессии.
