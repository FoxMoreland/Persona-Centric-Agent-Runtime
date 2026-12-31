package team.winefox.local;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import net.neoforged.fml.loading.FMLPaths;

import java.io.IOException;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.UUID;

/** This class runs only on the add-on I/O worker. */
final class LocalWire {
    static final Gson GSON = new Gson();
    final boolean live, community, orders;
    final String name, player;
    final UUID maid;
    final UUID owner;
    final Path root;
    final String dimension, world, controller, binding;
    private final int port;
    private final String token,chatToken;

    private LocalWire(JsonObject value) throws IOException {
        community="pcar-local-v1".equals(value.get("kind").getAsString());
        orders=community&&value.has("maid_orders")&&value.get("maid_orders").getAsInt()==1;
        if (!community && !"winefox-local-v2".equals(value.get("kind").getAsString())) throw new IOException();
        name = value.has("name") ? value.get("name").getAsString() : "同伴";
        player = value.has("player") ? value.get("player").getAsString() : "我";
        live=value.has("live") && value.get("live").getAsBoolean();
        owner = UUID.fromString(value.get("owner").getAsString());
        maid = UUID.fromString(value.get("maid").getAsString());
        root = Path.of(value.get("root").getAsString()).toAbsolutePath().normalize();
        Path saves = FMLPaths.GAMEDIR.get().resolve("saves").toAbsolutePath().normalize();
        if (!saves.equals(root.getParent()) || !root.toRealPath().equals(root)) throw new IOException();
        dimension = value.get("dimension").getAsString();
        world = value.get("world").getAsString();
        Path marker = root.resolve("winefox-instance.id");
        if (!Files.isRegularFile(marker, LinkOption.NOFOLLOW_LINKS) ||
                Files.size(marker)>80 || !Files.readString(marker).equals(world)) throw new IOException();
        controller = value.get("controller").getAsString();
        binding = value.get("binding").getAsString();
        port = value.get("port").getAsInt();
        token = value.get("key").getAsString();
        chatToken = value.get("chat_key").getAsString();
        if (port < 1024 || port>65535 || token.length()<32 || chatToken.length()<32 ||
                token.equals(chatToken)) throw new IOException();
    }

    static LocalWire load() throws IOException {
        Path path = FMLPaths.CONFIGDIR.get().resolve("pcar-local-link.json");
        if (!Files.exists(path, LinkOption.NOFOLLOW_LINKS))
            path = FMLPaths.CONFIGDIR.get().resolve("winefox-local-link.json");
        if (!Files.isRegularFile(path,LinkOption.NOFOLLOW_LINKS) || Files.size(path)>8192) return null;
        return new LocalWire(JsonParser.parseString(Files.readString(path)).getAsJsonObject());
    }

    JsonObject envelope(String epoch) {
        JsonObject o = new JsonObject();
        o.addProperty("binding",binding);
        o.addProperty("controller",controller);
        o.addProperty("epoch",epoch);
        return o;
    }

    JsonObject call(String operation, JsonObject args) throws IOException {
        return request(port,"/game",token,operation,args);
    }

    JsonObject chat(String epoch,String screen,String operation, JsonObject payload) throws IOException {
        JsonObject args=envelope(epoch);
        args.addProperty("owner",owner.toString());
        args.addProperty("maid",maid.toString());
        args.addProperty("world",world);
        args.addProperty("screen",screen);
        for(var entry:payload.entrySet()) {
            if(args.has(entry.getKey()))throw new IOException();
            args.add(entry.getKey(),entry.getValue());
        }
        return request(port,"/minecraft",chatToken,operation,args);
    }

    static JsonObject request(int port,String path,String key,String operation,JsonObject args) throws IOException {
        JsonObject message = new JsonObject();
        message.addProperty("method",operation);
        message.add("args",args);
        byte[] buf = GSON.toJson(message).getBytes(StandardCharsets.UTF_8);
        if (buf.length>126*1024) throw new IOException("oversize");
        URI uri = URI.create("http://127.0.0.1:"+port+path);
        HttpURLConnection conn=(HttpURLConnection)uri.toURL().openConnection(Proxy.NO_PROXY);
        conn.setInstanceFollowRedirects(false);
        conn.setUseCaches(false);
        conn.setConnectTimeout(400);
        conn.setReadTimeout(1800);
        conn.setRequestMethod("POST");
        conn.setRequestProperty("Content-Type","application/json");
        conn.setRequestProperty("Authorization","Bearer "+key);
        conn.setDoOutput(true);
        conn.setFixedLengthStreamingMode(buf.length);
        try {
            try(var out=conn.getOutputStream()){out.write(buf);}
            int status=conn.getResponseCode();
            if(status==409&&path.equals("/minecraft")){
                try(var err=conn.getErrorStream()){
                    if(err!=null){
                        String code=JsonParser.parseString(new String(err.readNBytes(2048),StandardCharsets.UTF_8))
                                .getAsJsonObject().get("error").getAsString();
                        if(code.matches("[a-z_]{2,80}"))throw new Rejected(code);
                    }
                }
            }
            if(status!=200)throw new IOException("local_refused_"+status);
            try(var in=conn.getInputStream()) {
                return JsonParser.parseReader(new java.io.InputStreamReader(in,StandardCharsets.UTF_8)).getAsJsonObject();
            }
        } finally {conn.disconnect();}
    }

    static final class Rejected extends IOException {
        Rejected(String reason){super(reason);}
    }

    void journal(String epoch,String op,String kind,String status) throws IOException {
        Path path=FMLPaths.CONFIGDIR.get().resolve(community ? "pcar-local-events.jsonl" : "winefox-local-events.jsonl");
        if(Files.isSymbolicLink(path))throw new IOException();
        JsonObject event=new JsonObject();
        event.addProperty("time",System.currentTimeMillis());
        event.addProperty("epoch",epoch);
        event.addProperty("id",op);
        event.addProperty("action",kind);
        event.addProperty("state",status);
        Files.writeString(path,GSON.toJson(event)+"\n",StandardOpenOption.CREATE,StandardOpenOption.APPEND,
                StandardOpenOption.DSYNC,LinkOption.NOFOLLOW_LINKS);
    }
}
