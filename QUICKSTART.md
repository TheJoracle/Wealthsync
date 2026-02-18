# WealthSync - Quick Start Guide

## 🚀 Deploy to Fly.io (5 steps)

### 1. Install Fly CLI
```bash
# Windows PowerShell:
powershell -Command "iwr https://fly.io/install.ps1 -useb | iex"

# Restart terminal after install
fly version
```

### 2. Login
```bash
fly auth signup
# OR
fly auth login
```

### 3. Navigate to project
```bash
cd C:\Users\hidde\Desktop\WealthSync
```

### 4. Launch (answer No to databases, No to deploy now)
```bash
fly launch
```

### 5. Create storage, set password, deploy
```bash
fly volumes create wealthsync_data --region ams --size 1
fly secrets set WEALTHSYNC_PASSWORD=YourPassword123
fly deploy
```

### 6. Open your app
```bash
fly open
```

**Login with the password you set above!**

---

## 📝 After Deployment

### Update code:
```bash
git add .
git commit -m "changes"
git push
fly deploy
```

### View logs:
```bash
fly logs
```

### Check status:
```bash
fly status
```

### Change password:
```bash
fly secrets set WEALTHSYNC_PASSWORD=NewPassword
```

---

## 💰 Cost
**$0/month** - Completely free tier

---

## 📚 Full Documentation
See [FLY_DEPLOYMENT.md](FLY_DEPLOYMENT.md) for complete guide.
