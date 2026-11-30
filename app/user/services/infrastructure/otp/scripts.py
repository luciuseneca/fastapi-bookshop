# KEYS: session, active index, issuance counter.
# ARGV: session ID, owner, purpose, code, session TTL, issue limit, window TTL.
CREATE_OTP = """
if redis.call("EXISTS", KEYS[2]) == 1 then
    return "active"
end
local issued = redis.call("GET", KEYS[3])
if issued and tonumber(issued) >= tonumber(ARGV[6]) then
    return "limited"
end
if redis.call("EXISTS", KEYS[1]) == 1 then
    return "collision"
end

if issued then
    redis.call("INCR", KEYS[3])
else
    redis.call("SET", KEYS[3], 1, "EX", ARGV[7])
end
redis.call("HSET", KEYS[1],
    "owner", ARGV[2], "purpose", ARGV[3], "code", ARGV[4], "attempts", 0)
redis.call("EXPIRE", KEYS[1], ARGV[5])
redis.call("SET", KEYS[2], ARGV[1], "EX", ARGV[5])
return "created"
"""

# KEYS: session, active index.
# ARGV: session ID, owner, expected purpose, submitted code, attempt limit.
VERIFY_OTP = """
local session = redis.call("HMGET", KEYS[1], "owner", "purpose", "code")
if session[1] ~= ARGV[2] or session[2] ~= ARGV[3]
    or redis.call("GET", KEYS[2]) ~= ARGV[1] then
    return "expired"
end

if session[3] == ARGV[4] then
    redis.call("DEL", KEYS[1], KEYS[2])
    return "verified"
end

if redis.call("HINCRBY", KEYS[1], "attempts", 1) >= tonumber(ARGV[5]) then
    redis.call("DEL", KEYS[1], KEYS[2])
    return "limited"
end
return "invalid"
"""

# KEYS: session, active index. ARGV: session ID.
CANCEL_OTP = """
if redis.call("GET", KEYS[2]) == ARGV[1] then
    redis.call("DEL", KEYS[1], KEYS[2])
end
"""
