module.exports = {
  apps: [
    {
      name: 'app',
      script: '/root/Trade2/app.py',
      cwd: '/root/Trade2',
      interpreter: '/root/Trade2/venv/bin/python',
      autorestart: true,
      watch: false,
      max_restarts: 10,
      env: {
        PYTHONUNBUFFERED: '1'
      }
    }
  ]
};
