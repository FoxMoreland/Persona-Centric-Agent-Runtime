package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.client.gui.entity.maid.ai.AIChatScreen;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.github.tartaricacid.touhoulittlemaid.inventory.container.AbstractMaidContainer;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import net.minecraft.client.KeyMapping;
import net.minecraft.client.Minecraft;
import net.minecraft.network.chat.Component;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.phys.EntityHitResult;
import net.neoforged.bus.api.EventPriority;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.loading.FMLPaths;
import net.neoforged.neoforge.client.event.InputEvent;
import net.neoforged.neoforge.client.event.RegisterKeyMappingsEvent;
import net.neoforged.neoforge.client.event.RenderFrameEvent;
import net.neoforged.neoforge.client.event.ScreenEvent;
import net.neoforged.neoforge.client.settings.KeyModifier;
import net.neoforged.neoforge.common.NeoForge;
import org.lwjgl.glfw.GLFW;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import team.winefox.local.mixin.HistoryAccess;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** A local binding remains recognizable while the workbench is offline. */
public final class PrivateChannel {
    static final Logger LOG=LoggerFactory.getLogger(WineFoxLocal.ID);
    static final ExecutorService IO=Executors.newSingleThreadExecutor(r->{
        Thread t=new Thread(r,"WineFox private I/O");
        t.setDaemon(true);
        return t;
    });
    private static final KeyMapping OPEN=new KeyMapping("key.winefox_local.private",
            GLFW.GLFW_KEY_J,"key.categories.winefox_local");
    private record Guard(Path root,UUID owner,UUID maid,String world){}
    private static volatile Guard guard;
    private static volatile WineFoxLocal mod;

    static void install(WineFoxLocal host,IEventBus bus){
        mod=host;
        bus.addListener(PrivateChannel::keys);
        NeoForge.EVENT_BUS.addListener(EventPriority.HIGHEST,PrivateChannel::onKey);
        NeoForge.EVENT_BUS.addListener(EventPriority.LOWEST,PrivateChannel::opening);
        NeoForge.EVENT_BUS.addListener(EventPriority.LOWEST,PrivateChannel::frame);
    }

    private static void keys(RegisterKeyMappingsEvent event){event.register(OPEN);}

    static void readGuard(Path root) throws IOException {
        if(root==null){guard=null;return;}
        Path saves=FMLPaths.GAMEDIR.get().resolve("saves").toAbsolutePath().normalize();
        if(!saves.equals(root.getParent()) || !root.equals(root.toRealPath())){guard=null;return;}
        Path marker=root.resolve("winefox-instance.id");
        Path file=root.resolve("pcar-companion.json");
        boolean community=Files.isRegularFile(file,LinkOption.NOFOLLOW_LINKS);
        if(!community)file=root.resolve("winefox-private.json");
        if(!Files.isRegularFile(file,LinkOption.NOFOLLOW_LINKS)){guard=null;return;}
        if(Files.size(file)>2048||!Files.isRegularFile(marker,LinkOption.NOFOLLOW_LINKS)||
                Files.size(marker)>80)throw new IOException();
        JsonObject data=JsonParser.parseString(Files.readString(file)).getAsJsonObject();
        String world=data.get("world").getAsString();
        String kind=community?"pcar-companion-v1":"winefox-private-v1";
        if(!kind.equals(data.get("kind").getAsString())||
                !world.equals(Files.readString(marker)))throw new IOException();
        guard=new Guard(root,UUID.fromString(data.get("owner").getAsString()),
                UUID.fromString(data.get("maid").getAsString()),world);
    }

    static String name(){ LocalWire w=wire();return w==null?"同伴":w.name; }
    static String player(){ LocalWire w=wire();return w==null?"我":w.player; }

    static boolean matches(LocalWire w){
        Guard g=guard;
        return g!=null && w!=null && g.root().equals(w.root)&&g.world().equals(w.world)&&
                g.maid().equals(w.maid)&&g.owner().equals(w.owner);
    }

    public static boolean blocks(EntityMaid maid){
        Guard g=guard;
        WineFoxLocal h=mod;
        return g!=null && h!=null && g.root().equals(h.session.path()) &&
                maid!=null && g.maid().equals(maid.getUUID());
    }

    private static boolean owner(Minecraft mc,EntityMaid maid){
        Guard g=guard;
        return g!=null && g.root().equals(mod.session.path()) && maid!=null &&
                g.maid().equals(maid.getUUID()) && mc.player!=null && mc.level!=null &&
                mc.player.isAlive() && !mc.player.isSpectator() && g.owner().equals(mc.player.getUUID()) &&
                mc.getSingleplayerServer()!=null && mc.getSingleplayerServer()==mod.session.server() &&
                !mc.getSingleplayerServer().isPublished() && mc.level.getEntity(maid.getId())==maid &&
                maid.isAlive() && !maid.isRemoved() && maid.isTame() && g.owner().equals(maid.getOwnerUUID());
    }

    private static AbstractMaidContainer leftover;
    private static int gameplayFrames;

    static void finishWardrobe(Minecraft mc){
        // YSM can return directly to the world from a maid menu. Let vanilla notify
        // both sides of the close after input has actually returned to gameplay.
        LocalWire w=wire();
        if(mc.player==null || mc.screen!=null || mc.getOverlay()!=null || mc.isPaused() ||
                !mc.isWindowActive() || !mc.mouseHandler.isMouseGrabbed() ||
                !(mc.player.containerMenu instanceof AbstractMaidContainer menu) ||
                !menu.getCarried().isEmpty() || !matches(w) || !w.community || !owner(mc,menu.getMaid())){
            leftover=null;
            gameplayFrames=0;
            return;
        }
        if(leftover!=menu){leftover=menu;gameplayFrames=0;}
        if(++gameplayFrames<4)return;
        leftover=null;
        gameplayFrames=0;
        mc.player.closeContainer();
        LOG.info("PCAR closed the paired maid inventory after returning to the world");
    }

    static boolean live(Minecraft mc,EntityMaid maid,String epoch,String controller){
        if(!owner(mc,maid)||!mc.isWindowActive()||mc.getOverlay()!=null||mc.isPaused())return false;
        WineFoxLocal h=mod;
        LocalWire w=h.link;
        WineFoxLocal.Sample snap=h.sample;
        return matches(w) && h.contact!=0 && System.nanoTime()-h.contact<1_600_000_000L &&
                h.session.epoch().equals(epoch)&&controller.equals(w.controller)&&snap!=null&&
                snap.epoch().equals(epoch)&&"running".equals(snap.state());
    }

    static LocalWire wire(){return mod.link;}
    static String motion(){return mod.motion;}
    static boolean confirmed(WineFoxLocal.Window window){return window.equals(mod.confirmedWindow);}
    static String epoch(){return mod.session.epoch();}

    private static void onKey(InputEvent.Key event) {
        Minecraft mc=Minecraft.getInstance();
        if(event.getAction()!=GLFW.GLFW_PRESS||mc.screen!=null||mc.getOverlay()!=null||
           !mc.isWindowActive()||mc.player==null||mc.level==null||!mc.mouseHandler.isMouseGrabbed())return;
        int key=event.getKey(),scan=event.getScanCode();
        KeyMapping chat=mc.options.keyChat;
        KeyModifier modifier=KeyModifier.getActiveModifiers().stream().findFirst().orElse(KeyModifier.NONE);
        boolean aim=chat.matches(key,scan)&&chat.getKeyModifier()==modifier;
        EntityMaid target=null;
        if(aim && mc.hitResult instanceof EntityHitResult hit &&
                hit.getEntity() instanceof EntityMaid maid && blocks(maid)){
            target=maid;
            chat.consumeClick();
        }else if(OPEN.matches(key,scan)&&OPEN.getKeyModifier()==modifier){
            OPEN.consumeClick();
            for(Entity e:mc.level.entitiesForRendering()){
                if(e instanceof EntityMaid maid && blocks(maid)){target=maid;break;}
            }
            if(target==null)Pairing.select(mc,mod);
        }
        if(target==null)return;
        // Opening synchronously prevents TLM's ordinary key listener from requesting native history.
        open(mc,target,aim?"target":"shortcut");
    }

    private static void open(Minecraft mc,EntityMaid maid,String reason){
        LOG.info("WineFox private window: {}",reason);
        mc.setScreen(new PrivateScreen(maid));
    }

    private static void opening(ScreenEvent.Opening event){
        EntityMaid maid=null;
        if(event.getNewScreen() instanceof AIChatScreen chat)maid=chat.getMaid();
        else if(event.getNewScreen() instanceof HistoryAccess page)maid=page.winefox$target();
        if(blocks(maid)){
            LOG.info("WineFox private window: native fallback");
            event.setNewScreen(new PrivateScreen(maid));
        }
    }

    public static void voiceDisabled(){
        LOG.info("WineFox bound voice suppressed before record");
        Minecraft mc=Minecraft.getInstance();
        mc.gui.setOverlayMessage(Component.literal(name()+" · 本地私聊只接收文字"),false);
    }

    private static void frame(RenderFrameEvent.Post event){
        if(Minecraft.getInstance().screen instanceof PrivateScreen page)page.afterFrame();
    }
}
