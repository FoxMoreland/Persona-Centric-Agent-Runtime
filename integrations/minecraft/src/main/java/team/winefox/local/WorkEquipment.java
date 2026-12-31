package team.winefox.local;

import com.github.tartaricacid.touhoulittlemaid.compat.gun.common.GunCommonUtil;
import com.github.tartaricacid.touhoulittlemaid.compat.slashblade.SlashBladeCompat;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import com.google.gson.JsonObject;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.item.ItemStack;
import net.neoforged.fml.ModList;

import java.util.Optional;

/** Optional integrations are resolved only for installed mod items. */
final class WorkEquipment {
    private WorkEquipment(){}
    private static final String STATE="mods.flammpfeil.slashblade.capability.slashblade.";
    private static final String GUN="com.tacz.guns.api.item.";
    private static final String SBW="com.atsuishio.superbwarfare.data.gun.GunData";
    static boolean blade(ItemStack s){return !s.isEmpty()&&SlashBladeCompat.isSlashBladeItem(s);}
    static String itemId(ItemStack s){
        if(s.isEmpty())return "";
        if (blade(s)) {
            // The special art distinguishes two blades with the same translated display name.
            try {
                Object state=getState(s);
                if (state!=null) {
                    Object key=Class.forName(STATE+"ISlashBladeState").getMethod("getSlashArtsKey").invoke(state);
                    if (key!=null) return MaidField.item(s)+"/"+key;
                }
            } catch (ReflectiveOperationException|LinkageError|RuntimeException ignored) {
                return MaidField.item(s);
            }
        }
        ResourceLocation gun=GunCommonUtil.getGunId(s);
        return gun==null?MaidField.item(s):gun.toString();
    }

    record Ammo(int ready,boolean spare){}
    static Ammo supplies(EntityMaid maid,ItemStack stack){
        try{
            if(stack.isEmpty())return null;
            if(MaidField.item(stack).startsWith("tacz:")&&ModList.get().isLoaded("tacz")){
                var api=Class.forName(GUN+"IGun");
                var gun=api.getMethod("getIGunOrNull",ItemStack.class).invoke(null,stack);
                if(gun==null)return null;
                int left=(int)api.getMethod("getCurrentAmmoCount",ItemStack.class).invoke(gun,stack);
                if((boolean)api.getMethod("hasBulletInBarrel",ItemStack.class).invoke(gun,stack))left++;
                var ammo=Class.forName(GUN+"IAmmo");
                var from=ammo.getMethod("getIAmmoOrNull",ItemStack.class);
                var accepts=ammo.getMethod("isAmmoOfGun",ItemStack.class,ItemStack.class);
                boolean spare=(boolean)api.getMethod("useDummyAmmo",ItemStack.class).invoke(gun,stack)
                    && (int)api.getMethod("getDummyAmmoAmount",ItemStack.class).invoke(gun,stack)>0;
                var inv=maid.getAvailableInv(false);
                for(int i=0;i<inv.getSlots()&&!spare;i++){
                    ItemStack s=inv.getStackInSlot(i);
                    Object item=from.invoke(null,s);
                    if(item!=null&&(boolean)accepts.invoke(item,stack,s))spare=true;
                    if(MaidField.item(s).startsWith("tacz:ammo_box"))spare=true;
                }
                return new Ammo(left,spare);
            }
            if(MaidField.item(stack).startsWith("superbwarfare:")&&ModList.get().isLoaded("superbwarfare")){
                var api=Class.forName(SBW);
                Object gun=api.getMethod("from",ItemStack.class).invoke(null,stack);
                if(gun==null)return null;
                int shots=(int)api.getMethod("currentAvailableAmmo",Entity.class).invoke(gun,maid);
                int reserve=(int)api.getMethod("countBackupAmmo",net.neoforged.neoforge.items.IItemHandler.class)
                                .invoke(gun,maid.getAvailableInv(false));
                boolean spare=(boolean)api.getMethod("hasInfiniteBackupAmmo",Entity.class).invoke(gun,maid);
                return new Ammo(shots,spare||reserve>0);
            }
        }catch(ReflectiveOperationException|LinkageError|RuntimeException ignored){
            // An unknown revision must not silently report "empty".
        }
        return null;
    }

    record Blade(String key,String name,String combo,boolean locked,int cost,int souls,int ticks) {}
    private static Object getState(ItemStack stack) throws ReflectiveOperationException {
        return ((Optional<?>)Class.forName(STATE+"BladeStateAccess").getMethod("of",ItemStack.class)
                          .invoke(null,stack)).orElse(null);
    }
    static Blade facts(EntityMaid m,ItemStack s){
        if(!blade(s))return null;
        try{
            var api=Class.forName(STATE+"ISlashBladeState");
            var state=getState(s);
            if(state==null)return null;
            var art=api.getMethod("getSlashArts").invoke(state);
            String key=String.valueOf(api.getMethod("getSlashArtsKey").invoke(state));
            String name=art==null?"":((Component)art.getClass().getMethod("getDescription").invoke(art)).getString();
            int cost=art==null?0:(int)art.getClass().getMethod("getProudSoulCost").invoke(art);
            boolean locked=art==null||!s.isEnchanted()||(boolean)api.getMethod("isBroken").invoke(state)
                ||(boolean)api.getMethod("isSealed").invoke(state);
            int souls=(int)api.getMethod("getProudSoulCount").invoke(state);
            int ticks=(int)api.getMethod("getFullChargeTicks",LivingEntity.class).invoke(state,m);
            return new Blade(key,name,String.valueOf(api.getMethod("getComboSeq").invoke(state)),locked,cost,souls,ticks);
        }catch(ReflectiveOperationException|LinkageError|RuntimeException ignored){return null;}
    }
    static boolean target(ItemStack stack, Entity target){
        try{
            var data=getState(stack);
            if(data==null)return false;
            Class.forName(STATE+"ISlashBladeState").getMethod("setTargetEntityId",Entity.class).invoke(data,target);
            return true;
        }catch(ReflectiveOperationException|LinkageError|RuntimeException ignored){return false;}
    }
    static void describe(JsonObject out,EntityMaid maid,ItemStack s,String kind){
        if(kind.equals("gun")){
            var ammo=supplies(maid,s);
            if(ammo!=null)out.addProperty("ammo",ammo.ready());
        }
        if(!kind.equals("blade"))return;
        var b=facts(maid,s);
        if(b!=null){
            if(!b.name().isBlank())out.addProperty("art",b.name());
            out.addProperty("sealed",b.locked());
            out.addProperty("souls",b.souls());
            out.addProperty("cost",b.cost());
        }
    }
}
