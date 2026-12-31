-- Only the application role can authenticate over the private network.
-- Local administration uses the postgres account over the Unix socket.
BEGIN;
\getenv app_password POSTGRES_PASSWORD
CREATE ROLE dashhog LOGIN PASSWORD :'app_password';
ALTER DATABASE dashhog OWNER TO dashhog;
ALTER ROLE postgres PASSWORD NULL;
COMMIT;
