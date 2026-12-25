from fastapi import APIRouter, Depends, Header, HTTPException
import os
from state_store import store

router = APIRouter(prefix="/api/custom", tags=["Future Features"])

# Future mein jo bhi naya feature add karein, uska naam yahan list mein jod dein
# Admin Panel ke "Future Plugins" tab mein wo automatically dikhne lagega!
REGISTERED_PLUGINS = [
    {
        "id": "health_check_plugin",
        "name": "Quick System Check",
        "description": "Demo plug-in: check karta hai ki aapka future feature system 100% connected hai.",
        "endpoint": "/api/custom/quick-check",
        "method": "GET"
    }
]


def verify_admin(x_admin_pass: str = Header(default="")):
    admin_pass = os.environ.get("ADMIN_PASS", "admin123")
    if x_admin_pass != admin_pass:
        raise HTTPException(status_code=403, detail="Unauthorized Admin")
    return True


@router.get("/list")
async def list_plugins(_: bool = Depends(verify_admin)):
    return {"plugins": REGISTERED_PLUGINS, "custom_data": store.data.get("custom_data", {})}


@router.get("/quick-check")
async def quick_check(_: bool = Depends(verify_admin)):
    return {
        "ok": True,
        "message": "Future Feature System 100% active hai! Naye tools seedhe custom_features.py mein add kar sakte hain."
    }
