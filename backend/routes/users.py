"""
User management routes
"""
from fastapi import APIRouter, HTTPException
from typing import List, Dict, Any
from utils.mongodb import get_database

router = APIRouter()


@router.get("/allowed")
async def get_allowed_users() -> Dict[str, Any]:
    """
    Get allowed users from MongoDB 'users' collection
    
    Returns:
        Dict with list of usernames
        
    Example MongoDB document format:
    {
      "_id": {"$oid": "6941ba3f3d22805f93a09487"},
      "username": "subhashnerella"
    }
    """
    try:
        # Get MongoDB database
        db = get_database()
        if db is None:
            raise HTTPException(
                status_code=503,
                detail="MongoDB is not available. Check connection settings."
            )
        
        # Get users collection
        users_collection = db["users"]
        
        # Fetch all users and extract usernames
        users_cursor = users_collection.find({}, {"username": 1, "_id": 0})
        usernames = [user.get("username") for user in users_cursor if user.get("username")]
        
        # Convert to lowercase for consistency with frontend
        usernames = [username.lower() for username in usernames]
        
        print(f"[Users API] Fetched {len(usernames)} allowed users from MongoDB")
        
        return {
            "success": True,
            "users": usernames,
            "count": len(usernames)
        }
        
    except Exception as e:
        print(f"[Users API] Error fetching allowed users: {e}")
        import traceback
        traceback.print_exc()
        raise HTTPException(
            status_code=500,
            detail=f"Error fetching allowed users: {str(e)}"
        )

