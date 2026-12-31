package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import net.minecraft.client.Minecraft;
import net.minecraft.network.chat.Component;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.phys.EntityHitResult;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.UUID;

/** The user picks an entity in-game. Only the workbench can confirm a pending offer. */
final class Pairing {
    private Pairing() {}

    private static void notice(Minecraft mc, WineFoxLocal.Session session, String text) {
        mc.execute(() -> {
            if (mc.player != null && mc.getSingleplayerServer()==session.server())
                mc.player.displayClientMessage(Component.literal(text), false);
        });
    }

    static void select(Minecraft mc, WineFoxLocal mod) {
        WineFoxLocal.Session session = mod.session;
        var server = session.server();
        if (server == null || mc.getSingleplayerServer()!=server || server.isPublished()
                || mc.player==null || mc.player.isSpectator()) return;
        if (!(mc.hitResult instanceof EntityHitResult hit) || !(hit.getEntity() instanceof EntityMaid chosen)) {
            notice(mc, session, "PCAR · 在工作台开始配对，准星对着自己的女仆再按私聊键。");
            return;
        }
        UUID owner=mc.player.getUUID(), maid=chosen.getUUID();
        server.execute(() -> {
            ServerPlayer player=server.getPlayerList().getPlayer(owner);
            if (session!=mod.session || !server.isSingleplayer() || server.isPublished() ||
                    server.getPlayerList().getPlayerCount()!=1 || player==null ||
                    !server.isSingleplayerOwner(player.getGameProfile()) || player.isSpectator() ||
                    !player.isAlive() || !(player.serverLevel().getEntity(maid) instanceof EntityMaid entity)
                    || !entity.isTame() || !entity.isAlive() || !owner.equals(entity.getOwnerUUID())
                    || entity.distanceToSqr(player)>64) {
                notice(mc, session, "PCAR · 请靠近你已驯服的女仆。");
                return;
            }
            JsonObject data = new JsonObject();
            data.addProperty("root",session.path().toString());
            data.addProperty("owner",owner.toString());
            data.addProperty("maid",maid.toString());
            data.addProperty("dimension",player.serverLevel().dimension().location().toString());
            data.addProperty("time",server.overworld().getGameTime());
            data.addProperty("label",entity.getDisplayName().getString());
            data.addProperty("model",MaidField.usesYsm(entity) ? entity.getYsmModelId() : entity.getModelId());
            PrivateChannel.IO.execute(() -> {
                try {
                    if (session!=mod.session) return;
                    String dir=System.getenv("LOCALAPPDATA");
                    if (dir==null) throw new IOException();
                    Path file=Path.of(dir,"PCAR","bridge","offer.json");
                    if (!Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS) || Files.size(file)>4096 ||
                            !file.toRealPath().equals(file)) throw new IOException();
                    JsonObject offer=JsonParser.parseString(Files.readString(file)).getAsJsonObject();
                    if (!"pcar-offer-v1".equals(offer.get("kind").getAsString()) ||
                            offer.get("expires").getAsLong()<=System.currentTimeMillis()/1000) throw new IOException();
                    data.addProperty("id",offer.get("id").getAsString());
                    int port=offer.get("port").getAsInt();
                    String key=offer.get("key").getAsString();
                    if (port<1024 || port>65535 || !key.matches("[a-zA-Z0-9_-]{32,64}")) throw new IOException();
                    JsonObject reply=LocalWire.request(port,"/pairing",key,"select",data);
                    notice(mc,session,"PCAR · "+reply.get("name").getAsString()+"   "+
                            reply.get("code").getAsString()+"   请回工作台确认配对。");
                } catch(Exception ex) {
                    notice(mc,session,"PCAR · 请在本机工作台打开 Minecraft，点「开始配对」后再试。");
                }
            });
        });
    }
}
